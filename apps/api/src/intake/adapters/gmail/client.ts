// The Gmail and Pub/Sub REST calls the API makes, behind small interfaces so tests use fakes.
// Gmail API v1: users.watch, users.stop, users.getProfile, users.history.list,
// users.messages.get(format=raw), users.messages.list.
// Pub/Sub v1: projects.subscriptions.pull and acknowledge (pull mode only).
import type { AuthClient } from "google-auth-library";

const GMAIL = "https://gmail.googleapis.com/gmail/v1/users";
const PUBSUB = "https://pubsub.googleapis.com/v1";

export interface HistoryPage {
  historyId: string;
  nextPageToken?: string;
  /** Message IDs added to the inbox, in history order, with the history record they came in. */
  added: Array<{ messageId: string; historyRecordId: string }>;
}

export interface RawMessage {
  id: string;
  threadId: string;
  raw: Buffer;
  historyId: string;
  internalDate: Date;
}

export interface GmailApi {
  watch(topicName: string): Promise<{ historyId: string; expiration: Date }>;
  /** users.stop: no more notifications for this mailbox. */
  stop(): Promise<void>;
  /** users.getProfile: the mailbox's own address and current history ID. */
  profile(): Promise<{ emailAddress: string; historyId: string }>;
  /** Throws `HistoryGoneError` when the start ID is too old (Gmail keeps about a week). */
  listHistory(startHistoryId: string, pageToken?: string): Promise<HistoryPage>;
  getRawMessage(id: string): Promise<RawMessage>;
  listRecentInbox(
    query: string,
    pageToken?: string,
  ): Promise<{ ids: string[]; nextPageToken?: string }>;
}

export interface PulledMessage {
  ackId: string;
  messageId: string;
  publishTime: string;
  data: string;
}

export interface PubSubApi {
  pull(subscription: string, maxMessages: number): Promise<PulledMessage[]>;
  acknowledge(subscription: string, ackIds: string[]): Promise<void>;
}

export class HistoryGoneError extends Error {
  override readonly name = "HistoryGoneError";
}

function statusOf(error: unknown): number | undefined {
  const candidate = error as { status?: unknown; response?: { status?: unknown } };
  const status = candidate.response?.status ?? candidate.status;
  return typeof status === "number" ? status : undefined;
}

interface HistoryResponse {
  historyId?: string;
  nextPageToken?: string;
  history?: Array<{
    id?: string;
    messagesAdded?: Array<{ message?: { id?: string; labelIds?: string[] } }>;
  }>;
}

export class GoogleGmailApi implements GmailApi {
  constructor(
    private readonly auth: AuthClient,
    private readonly userId = "me",
  ) {}

  #url(path: string): string {
    return `${GMAIL}/${encodeURIComponent(this.userId)}/${path}`;
  }

  async watch(topicName: string): Promise<{ historyId: string; expiration: Date }> {
    const response = await this.auth.request<{ historyId: string; expiration: string }>({
      url: this.#url("watch"),
      method: "POST",
      data: { topicName, labelIds: ["INBOX"], labelFilterBehavior: "INCLUDE" },
    });
    return {
      historyId: String(response.data.historyId),
      expiration: new Date(Number(response.data.expiration)),
    };
  }

  async stop(): Promise<void> {
    await this.auth.request({ url: this.#url("stop"), method: "POST" });
  }

  async profile(): Promise<{ emailAddress: string; historyId: string }> {
    const response = await this.auth.request<{ emailAddress: string; historyId: string }>({
      url: this.#url("profile"),
      method: "GET",
    });
    return {
      emailAddress: String(response.data.emailAddress).toLowerCase(),
      historyId: String(response.data.historyId),
    };
  }

  async listHistory(startHistoryId: string, pageToken?: string): Promise<HistoryPage> {
    try {
      const response = await this.auth.request<HistoryResponse>({
        url: this.#url("history"),
        method: "GET",
        params: {
          startHistoryId,
          historyTypes: "messageAdded",
          labelId: "INBOX",
          maxResults: 100,
          ...(pageToken ? { pageToken } : {}),
        },
      });
      const added: HistoryPage["added"] = [];
      for (const record of response.data.history ?? []) {
        for (const item of record.messagesAdded ?? []) {
          if (item.message?.id) {
            added.push({
              messageId: item.message.id,
              historyRecordId: String(record.id ?? startHistoryId),
            });
          }
        }
      }
      return {
        historyId: String(response.data.historyId ?? startHistoryId),
        nextPageToken: response.data.nextPageToken,
        added,
      };
    } catch (error) {
      if (statusOf(error) === 404) throw new HistoryGoneError("the history ID is too old");
      throw error;
    }
  }

  async getRawMessage(id: string): Promise<RawMessage> {
    const response = await this.auth.request<{
      id: string;
      threadId: string;
      raw: string;
      historyId: string;
      internalDate: string;
    }>({
      url: this.#url(`messages/${encodeURIComponent(id)}`),
      method: "GET",
      params: { format: "raw" },
    });
    const data = response.data;
    return {
      id: data.id,
      threadId: data.threadId,
      raw: Buffer.from(data.raw, "base64url"),
      historyId: String(data.historyId),
      internalDate: new Date(Number(data.internalDate)),
    };
  }

  async listRecentInbox(query: string, pageToken?: string) {
    const response = await this.auth.request<{
      messages?: Array<{ id: string }>;
      nextPageToken?: string;
    }>({
      url: this.#url("messages"),
      method: "GET",
      params: { q: query, labelIds: "INBOX", maxResults: 100, ...(pageToken ? { pageToken } : {}) },
    });
    return {
      ids: (response.data.messages ?? []).map((message) => message.id),
      nextPageToken: response.data.nextPageToken,
    };
  }
}

export class GooglePubSubApi implements PubSubApi {
  constructor(private readonly auth: AuthClient) {}

  async pull(subscription: string, maxMessages: number): Promise<PulledMessage[]> {
    const response = await this.auth.request<{
      receivedMessages?: Array<{
        ackId: string;
        message: { data?: string; messageId: string; publishTime: string };
      }>;
    }>({ url: `${PUBSUB}/${subscription}:pull`, method: "POST", data: { maxMessages } });
    return (response.data.receivedMessages ?? []).map((received) => ({
      ackId: received.ackId,
      messageId: received.message.messageId,
      publishTime: received.message.publishTime,
      data: received.message.data ?? "",
    }));
  }

  async acknowledge(subscription: string, ackIds: string[]): Promise<void> {
    if (ackIds.length === 0) return;
    await this.auth.request({
      url: `${PUBSUB}/${subscription}:acknowledge`,
      method: "POST",
      data: { ackIds },
    });
  }
}
