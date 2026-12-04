import { request } from './client'
import type { ActionResult, EntryRow, PageResult } from '@/data/types'

export type QueueView = 'pending' | 'done'

export type QueueRow = EntryRow & {
  复核编号: string
  咨询编号: string
  关联咨询ID: number
  咨询内容: string
  首选主题: string
  接续轮次: number
  入队时间: string
  队列状态: string
  领取人: string
  人工判定: string
  已受理判定来源: string
  训练样本编号: string
}

export type QueuePage = Omit<PageResult, 'items'> & { items: QueueRow[] }

export type QueueDetail = QueueRow & {
  原预测分类: string
  修正原因: string
  备注说明: string
  交接来源: string
  可提交: boolean
  占用提示: string
  办理位置: string
}

async function asJson<T>(response: Response): Promise<T> {
  return (await response.json()) as T
}

/** 待复核咨询视图：待领取/已办结两栏，服务端按主题、入队时间排序分页。 */
export async function listReviewQueue(
  view: QueueView,
  opts: { topic?: string; inquiry?: string; page?: number; size?: number } = {},
): Promise<QueuePage> {
  const query = new URLSearchParams({ view, page: String(opts.page ?? 1), size: String(opts.size ?? 20) })
  if (opts.topic) query.set('topic', opts.topic)
  if (opts.inquiry) query.set('inquiry', opts.inquiry)
  const response = await request(`/api/review-queue?${query}`)
  if (!response.ok) throw new Error('待复核咨询读取失败')
  return asJson<QueuePage>(response)
}

export async function getReviewTicket(id: number, agent: string): Promise<QueueDetail> {
  const query = new URLSearchParams({ agent })
  const response = await request(`/api/review-queue/${id}?${query}`)
  if (!response.ok) throw new Error('复核单详情读取失败')
  return asJson<QueueDetail>(response)
}

export async function traceReviewSample(inquiryId: number): Promise<Record<string, unknown>> {
  const response = await request(`/api/review-queue/trace/${inquiryId}`)
  if (!response.ok) throw new Error('训练样本追溯失败')
  return asJson(response)
}

function postAction(path: string, body: Record<string, unknown>): Promise<ActionResult> {
  return request(path, { method: 'POST', body: JSON.stringify(body) }).then((r) => asJson<ActionResult>(r))
}

export const claimTicket = (id: number, agent: string) =>
  postAction(`/api/review-queue/${id}/claim`, { agent })

export const saveTicketDraft = (id: number, agent: string, judgment: string, reason: string) =>
  postAction(`/api/review-queue/${id}/draft`, { agent, judgment, reason })

export const submitTicket = (id: number, agent: string, judgment: string, reason: string) =>
  postAction(`/api/review-queue/${id}/submit`, { agent, judgment, reason })

export const returnTicket = (id: number, agent: string) =>
  postAction(`/api/review-queue/${id}/return`, { agent })

export const handoverTicket = (id: number, agent: string) =>
  postAction(`/api/review-queue/${id}/handover`, { agent })
