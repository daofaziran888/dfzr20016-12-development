"""意图预测领域服务：TF-IDF 文本分类 + 置信度阈值 + 低置信度转人工复核。"""
from __future__ import annotations

from collections import Counter
from math import log, sqrt
import re
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def _tokenize(text: str) -> Counter:
    """中文按 bigram 切词，英文按单词切词。"""
    chunks = re.findall(r"[㐀-鿿]+|[a-z0-9]+", text.lower())
    tokens: Counter = Counter()
    for chunk in chunks:
        if chunk.isascii() or len(chunk) == 1:
            tokens[chunk] += 1
        else:
            for i in range(len(chunk) - 1):
                tokens[chunk[i : i + 2]] += 1
    return tokens


def _tfidf_vector(counts: Counter, doc_count: int, freq: Counter) -> dict[str, float]:
    return {
        t: (1 + log(n)) * (1 + log((1 + doc_count) / (1 + freq[t])))
        for t, n in counts.items()
    }


def _cosine_sim(a: dict[str, float], b: dict[str, float]) -> float:
    dot = sum(v * b.get(t, 0) for t, v in a.items())
    na = sqrt(sum(v * v for v in a.values()))
    nb = sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def _get_threshold(param_name: str, default: float) -> float:
    """从阈值配置模块读取配置值，未配置时使用默认值。"""
    for row in store.rows("threshold"):
        if row.get("参数名称") == param_name and row.get("status") == "已确认":
            try:
                return float(row.get("当前阈值", default))
            except (ValueError, TypeError):
                return default
    return default


class IntentPredictService(BaseModuleService):
    MODULE = "intent_predict"
    ENTITY = "预测结果"
    OPERATION_TERM = "确认预测"
    ACTION_HOLD = None
    LIST_FIELDS = ["原始咨询", "预测分类", "置信度分数", "预测时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["原始咨询", "预测分类", "置信度分数"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认预测": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _build_examples(self) -> list[tuple[str, str, str]]:
        """汇总训练样本并标注来源，来源用于复核结论生效后的样本追溯。

        返回 (类别, 样本文本, 样本来源) 三元组列表。
        """
        examples: list[tuple[str, str, str]] = []

        # 每个类别的关键词作为文档
        cat_keywords: dict[str, list[str]] = {}
        for cat in store.rows("category"):
            if cat.get("status") == "已确认" and cat.get("启用状态") == "已启用":
                cat_name = cat.get("类别名称", "")
                cat_keywords.setdefault(cat_name, [])
                for kw in str(cat.get("关键词集", "")).split(","):
                    if kw.strip():
                        cat_keywords[cat_name].append(kw.strip())
        for kw in store.rows("keyword_lib"):
            if kw.get("status") == "已确认" and kw.get("所属类别") in cat_keywords:
                cat_keywords[kw["所属类别"]].append(kw.get("关键词", ""))
        for cat_name, kw_list in cat_keywords.items():
            for kw_text in kw_list:
                if kw_text:
                    examples.append((cat_name, kw_text, f"类别关键词《{kw_text}》"))

        # 已确认的标注数据作为训练样本（含回流样本，标注编号可追溯到复核单）
        for row in store.rows("label_tool"):
            if row.get("status") == "已确认":
                label = row.get("标注类别")
                raw_text = row.get("原始文本")
                if label and raw_text:
                    source = row.get("登记编号") or "标注数据"
                    origin = row.get("来源复核单")
                    examples.append(
                        (label, raw_text, f"训练样本 {source}" + (f"（源自 {origin}）" if origin else ""))
                    )

        # human_review 已确认的修正记录（反馈回流，保留以兼容历史数据）
        for row in store.rows("human_review"):
            if row.get("status") == "已确认":
                corrected = row.get("人工判定")
                original_pred = row.get("原预测分类")
                reason = row.get("修正原因", "")
                if corrected and original_pred != corrected and reason:
                    examples.append((corrected, reason, f"复核修正 {row.get('登记编号', '')}"))

        return examples

    def predict_intent(self, text: str) -> dict[str, Any]:
        """对咨询文本执行 TF-IDF 意图分类，返回预测分类、置信度分数、参考样本与采用样本溯源。"""
        text = text.strip()
        if len(text) < 2:
            return {"预测分类": None, "置信度分数": 0.0, "参考样本": None, "需人工复核": True,
                    "采用样本": []}

        categories = [
            row for row in store.rows("category")
            if row.get("status") == "已确认" and row.get("启用状态") == "已启用"
        ]
        if not categories:
            return {"预测分类": None, "置信度分数": 0.0, "参考样本": None, "需人工复核": True,
                    "采用样本": []}

        examples = self._build_examples()
        if not examples:
            return {"预测分类": None, "置信度分数": 0.0, "参考样本": None, "需人工复核": True,
                    "采用样本": []}

        # TF-IDF 计算
        documents = [_tokenize(sample) for _, sample, _ in examples]
        freq = Counter()
        for doc in documents:
            freq.update(doc)
        doc_count = len(documents)

        query_vec = _tfidf_vector(_tokenize(text), doc_count, freq)
        doc_vecs = [_tfidf_vector(doc, doc_count, freq) for doc in documents]

        scores: dict[str, tuple[float, str, str]] = {}
        for (label, sample, source), vec in zip(examples, doc_vecs):
            sim = _cosine_sim(query_vec, vec)
            if label not in scores or sim > scores[label][0]:
                scores[label] = (sim, sample, source)

        ranked = sorted(scores, key=lambda lbl: scores[lbl][0], reverse=True)
        if not ranked:
            return {"预测分类": None, "置信度分数": 0.0, "参考样本": None, "需人工复核": True,
                    "采用样本": []}

        best_label = ranked[0]
        best_score, best_sample, best_source = scores[best_label]
        runner_up_score = scores[ranked[1]][0] if len(ranked) > 1 else 0.0

        # 从阈值配置读取判断标准
        min_conf = _get_threshold("min_confidence", 0.15)
        margin = _get_threshold("confidence_margin", 0.05)
        certain = best_score >= min_conf and best_score - runner_up_score >= margin

        # 真实被采用的样本：按相似度列出前三，含类别、分数与可追溯来源
        adopted = [
            {
                "预测分类": lbl,
                "相似度": round(scores[lbl][0], 4),
                "参考样本": scores[lbl][1],
                "样本来源": scores[lbl][2],
            }
            for lbl in ranked[:3]
        ]

        return {
            "预测分类": best_label if certain else f"{best_label}(低置信度)",
            "置信度分数": round(best_score, 4),
            "参考样本": best_sample,
            "需人工复核": not certain,
            "备选分类": ranked[1] if len(ranked) > 1 else None,
            "备选分数": round(runner_up_score, 4) if len(ranked) > 1 else 0.0,
            "采用样本": adopted,
            "最佳样本来源": best_source,
        }

    def compute_model_stats(self) -> dict[str, Any]:
        """基于已确认的预测结果和人工复核计算模型统计数据。"""
        predictions = [
            row for row in store.rows("intent_predict")
            if row.get("status") == "已确认"
        ]
        reviews = [
            row for row in store.rows("human_review")
            if row.get("status") == "已确认"
        ]

        total = len(predictions)
        reviewed = len(reviews)
        correct = sum(
            1 for pred in predictions
            if any(
                rev.get("登记编号") == pred.get("登记编号") and
                rev.get("原预测分类") == rev.get("人工判定")
                for rev in reviews
            )
        )

        return {
            "total_predictions": total,
            "reviewed_count": reviewed,
            "correct_count": correct,
            "accuracy": round(correct / total, 4) if total else 0.0,
            "review_ratio": round(reviewed / total, 4) if total else 0.0,
        }
