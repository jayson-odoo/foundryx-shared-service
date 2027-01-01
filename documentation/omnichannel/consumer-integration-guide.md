# Foundryx Omnichannel - Consumer Integration Guide

**Audience:** the system engineer of a consumer application that wants to send and receive WhatsApp messages through the Foundryx Omnichannel shared service.

**What you get:** a REST API to send WhatsApp messages of every type, a webhook feed of inbound messages / delivery receipts / reactions, and a media endpoint - all against a WhatsApp number that Foundryx hosts and operates on your behalf (Foundryx is the Meta Tech Provider; you never touch the Meta Graph API directly).

> **Base URL.** Everything below is relative to your Foundryx deployment origin. In these examples we use `https://YOUR-FOUNDRYX-HOST` (e.g. `https://icp-demo.foundryx.my/be`). Ask your Foundryx operator for the exact origin; all consumer paths hang off it.

> **Changelog**
>
> | Date | Change |
> |----|----|
> | **2026-12-31** | **Voice notes and refused files on WhatsApp** (sections 4.2, 7). Every voice note leaves with one channel, also when the recording is stereo. When WhatsApp fails a message, `errorMessage` carries Meta's reason behind the title when Meta gives one, for example `Media upload error: ...`; phone numbers in it read `[number]`. `errorCode` does not change: decide on the code, not on the text. Additive. |
> | **2026-12-30** | **Assign to: an AI agent** (section 6c). The step can give a chat to one of your AI agents, once your app declares `assign_ai_agent` with the input `alsoFromPerson` and your frontend passes `adapter.aiAgents` (builder package 0.7.0). Additive: without them nothing changes, and Call Host App steps that name `assign_ai_agent` keep working. |
> | **2026-12-28** | **The channel of a host call** (section 6c). `assign_staff`, `update_field` and `read_contact` now also carry `channelId` when the trigger names no channel (a tag, a closed conversation, a field, a lifecycle stage): the channel of the contact's latest message when the run started, or the one the run itself wrote on. A trigger that names a channel keeps it. A Call Host App action that declares an optional `channelId` input gets it too when the author left it empty. The `host.action` event does not change. Additive. |
> | **2026-12-28** | **A changed host address needs the secret** (section 6c). `PUT /host-connection` and `PUT /host-connection/this-key` answer `422 invalid_request` when `url` changes and `secret` is missing; send the current secret or a new one. A PUT with the same `url` still needs no secret. |
> | **2026-12-28** | **Trigger filters and close values** (section 6c). Conversation opened and closed take `source`; Lifecycle updated takes several stages; a close gives later steps its times, message counts and assignee. Additive: a stored single stage id keeps working. |
> | **2026-12-28** | **Run details** (section 6c). With `X-Fx-Api-Version: 4` a run has `contactId`, `contactName`, `channelId`, `channelName` and `stopReason`, and a run node has `visit`. |
> | **2026-12-28** | **Revoking a key can switch off what was made with it** (sections 6a, 6e, 7). The partner revoke accepts an optional body `{"switchOff": true}`, which also switches off the incoming webhooks and automations made with the key. Without a body it does what it did before, and the answer is unchanged. After an incoming webhook is switched off, `secretSet` is `false` until a new secret is made. Additive. |
> | **2026-12-28** | **Incoming webhook: how repeats are handled** (section 6a). A signed request starts at most one run: the same timestamp and body sent again answer `duplicate: true`, as a repeated event id does. The signature, headers and answers do not change. |
> | **2026-12-28** | **Update contact field over the host connection** (sections 6c, 7). Declare the action `update_field` and a workflow's change to one of your own fields comes as a signed host call to the address of the key that made the workflow, instead of the `host.action` event. For the workspace's own registration nothing changes until you declare it. A key with a registration of its own (a test server) no longer uses the event: declare the action there first. |
> | **2026-12-28** | **Incoming webhook** (section 6a). A new trigger `omnichannel.incoming_webhook`, `GET /workflows/{id}/incoming-webhook`, `POST /workflows/{id}/incoming-webhook/secret` and the signed public route `POST /hooks/{hookId}`. Additive. |
> | **2026-12-28** | **Shortcuts from a chat** (section 6a). `GET /workflows/shortcuts`; `POST /workflows/{id}/runs` takes `startedBy` and `requestId` and checks the form's values; version 4 runs carry `startedByName`. |
> | **2026-12-28** | **Stop when and running automations** (section 6a). `sender.automated` on `POST /messages`, optional `actor` on conversation open/close, `GET /contacts/{identifier}/runs`, Stop, and the opt-in `automation.run` webhook. Additive. |
> | **2026-12-28** | **Changes your app made** (section 6a). New `POST /contacts/{identifier}/events` for assignment and field changes: it starts Conversation assigned and Contact field updated automations. Additive. |
> | **2026-12-28** | **Tags and lifecycle stages under the workspace key** (section 6a). New `GET`/`POST /contact-tags`, `GET /lifecycle-stages` and `POST /contacts/{identifier}/tags` (add and remove, leaving the rest). Additive. |
> | **2026-12-27** | **Which chat was closed or opened, version 4** (sections 3b, 7). At payload version 4, `contact.updated` carries `statusChange {status, channelId, source, runId}` when a change moves the conversation into or out of closed, and a version 4 endpoint also gets a `contact.updated` when a customer message reopens a closed conversation. Versions 1 to 3 are unchanged. |
> | **2026-12-27** | **Note event** (section 7). New opt-in webhook event `message.note`: a note saved by a workflow's Add comment step. Additive: an endpoint that does not subscribe sees no change. |
> | **2026-12-27** | **Assign to step, and a test server's own host registration** (section 6c). New workflow step `omnichannel.assign_to`, offered once your app declares `assign_staff` with a `mode` input. New `GET` / `PUT` / `DELETE /host-connection/this-key`: the host calls of automations made with that key go to its own address. Nothing changes for an app that uses neither. |
> | **2026-12-22** | **Ad referral, version 3** (sections 3b, 6e, 7, 9.1). When a customer starts or resumes a chat from a Meta Click to WhatsApp, Click to Messenger or Click to Instagram ad, Foundryx now keeps the ad's identifiers. At payload version 3 (`X-Fx-Api-Version: 3`, or an endpoint with `payloadVersion: 3`) `MessageItem` gains `referral` (null when the message did not come from an ad), and a new `contact.referral` event reports an ad click on an existing thread that carried no message. Versions 1 and 2 are unchanged byte for byte, and an endpoint below version 3 is never sent `contact.referral`. Past messages have no referral: Meta did not send it to us before. |
> | **2026-12-22** | **All runs and run retention under the API key** (section 6c). New `GET /workflows/runs` (every run of every workflow your workspace owns, newest first, filters `workflow_id`, `status`, `from`, `to`) and `GET` / `PUT /workflows/settings` (`runRetentionDays`, 1 to 3650, default 30). Additive and not breaking: no existing route, field or code changes. |
> | **2026-12-21** | **Embed assertion `exp` is enforced** (section 12.2). An embed assertion must carry `exp`, at most 15 minutes ahead (60 s clock-skew allowance); otherwise `POST /embed/session` answers `401 invalid_assertion` with "Assertion must carry an exp claim." or "Assertion exp must be at most 15 minutes ahead." The guide already documented `exp = iat + 900`, so an assertion minted as documented is unaffected. |
> | **2026-11-24** | **Partner API: Page list hardening** (section 6e, "Connecting a Facebook Page"). On the Foundryx Page list, a Page id that was not offered now counts toward the per-address throttle, and the third such id ends the session `FAILED` with the new `errorCode` `page_select_attempts_exceeded` (the browser returns to your `returnUrl` with `status=failed`). The Foundryx page only sends Page ids from its own list, so this happens only to a tampered request. Additive: no route or field changes. |
> | **2026-11-24** | **Partner API: hosted Facebook Page connect** (section 6e, "Connecting a Facebook Page (Messenger and Instagram)"). `POST /partner/workspaces/{workspaceId}/connect-sessions` accepts `"channelType": "FACEBOOK"`: the user signs in with Facebook, picks one Page on the Foundryx page, and `complete` creates a `FACEBOOK` (Messenger) channel for the Page and an `INSTAGRAM` channel for its linked Instagram professional account. New `errorCode` values `no_page_found`, `page_not_found`, `page_in_use`. The public `/connect/wa-callback` answer gains `pagePicker` for this flow, and a new public `POST /api/v1/omnichannel/connect/page-select` (used only by the Foundryx page) with code `invalid_page` (422). Off until the deployment configures it. Additive: WhatsApp sessions, every existing field and code are unchanged. |
> | **2026-11-20** | **Partner API: hosted WhatsApp connect sessions** (section 6e, "Connecting WhatsApp numbers"). New `POST /partner/workspaces/{workspaceId}/connect-sessions` returns a Meta sign-up link for one of your workspaces; the user signs in to Meta and is sent back to your `returnUrl`, whose origin must be one of the partner key's allowed return origins. Then `GET /partner/connect-sessions/{id}`, `POST /partner/connect-sessions/{id}/complete` (creates one channel per number of the Meta account that is not connected anywhere yet) and `POST /partner/connect-sessions/{id}/cancel`. New public `POST /api/v1/omnichannel/connect/wa-callback`, used only by the sign-up page. New codes `connect_not_configured` (503), `connect_session_not_found` (404), `invalid_return_url` (422), `connect_session_not_authorized` (409). Off until the deployment configures it. Additive: no existing route, field or code changes. |
> | **2026-11-20** | **Partner API: client apps** (section 6e). Every workspace and partner key now belongs to a **client app** (one consuming application inside a tenant; a tenant may hold several). Each existing workspace became (or joined) the client app named after it, and existing partner keys belong to the tenant's default client app (the one of its default workspace). A partner key can be minted for a specific client app. Partner routes are limited to the calling key's client app: `GET /partner/workspaces` lists only that client app's workspaces, a workspace of another client app answers the same `404 workspace_not_found`, and `externalOrgId` is unique per client app. `GET /partner/me` gains `clientAppId` and `clientAppName`. A disabled client app answers `403 client_app_disabled` on partner routes only. Nothing changes for workspace keys (`fxw_live_`), webhooks, the dashboard or any route in sections 3 to 6d. |
> | **2026-11-20** | **Partner API: disconnect a channel** (section 6e). New `POST /partner/workspaces/{workspaceId}/channels/{channelId}/disconnect` disconnects one number of one of your workspaces exactly as a dashboard disconnect does (the channel is no longer listed, `channel.updated` fires, Meta is not called) and answers the workspace's remaining channels. A channel that is unknown, already disconnected or of another workspace answers `404 channel_not_found`; a workspace outside your client app `404 workspace_not_found`. Additive: no existing route, field or code changes. |
> | **2026-11-18** | **Partner API: one workspace key per organisation** (section 6e). `POST /partner/workspaces/{workspaceId}/api-keys` mints an ordinary `fxw_live_` workspace key (shown once) that works on the existing API unchanged; list and revoke (revoke pauses the key's webhook endpoints, as a dashboard revoke does). Additive: existing keys keep exactly their power; no existing route or field changes. |
> | **2026-11-18** | **Partner API: workspaces per organisation** (section 6e). `PUT /partner/workspaces/{externalOrgId}` creates or returns the organisation's workspace (idempotent), plus list, get and channel list. Every route is limited to the partner key's tenant with one uniform `404 workspace_not_found`. Additive: existing routes and fields are unchanged. |
> | **2026-11-18** | **Delivery history and contact list filters** (sections 6a, 7). New `GET /webhooks/{id}/deliveries?status=&limit=&before=` returns the delivery history of one of your own endpoints, newest first (no event body, no secret); another workspace's endpoint answers the same `404 not_found` as an unknown id. `GET /contacts` takes two optional filters: `updatedSince` (contacts changed or messaged after an ISO 8601 instant) and `channelId` (contacts with an identity on that channel; a channel outside your workspace answers `404 channel_not_found`, as on `GET /templates`). Additive: a request without the new parameters gets exactly today's response, and no existing response gains a field. |
> | **2026-11-18** | **Per-number WhatsApp window, opt-in per workspace** (section 4.1). A workspace (or a whole tenant) can switch on per-number window enforcement. When on, a free-form WhatsApp send is allowed only while the customer's 24h window is open on the number you send from; a send on a number the customer has not written to in 24h answers the existing `409 csw_window_closed` at once instead of `202` and a later `FAILED` from Meta. Templates are always allowed. Off by default: a workspace that has not opted in sees no change at all, and no response gains a field. |
> | **2026-11-18** | **Partner API: partner key** (section 6e). New tenant-scoped partner key (`fxp_live_...`), minted from the dashboard by a tenant admin with the new Partner API Keys permission, and `GET /api/v1/omnichannel/partner/me`. Additive: workspace keys and every existing route, field and code are unchanged; a partner key is refused (`401 invalid_api_key`) on existing routes. |
> | **2026-11-18** | **Channel connection state and `channel.updated`** (sections 3b, 5a, 7). At payload version 2, each item of the channel list (§5a) gains `connectionState` (`CONNECTED`, `NEEDS_RECONNECT`, `PAUSED`, `DISCONNECTED`); `status` keeps its four values. New opt-in webhook event type `channel.updated` (`data` = `{ "channel": <channel item> }`) fires when a channel is connected, paused or resumed, disconnected or restored, or its token stops or starts working again. Only endpoints that list `channel.updated` receive it; no existing endpoint does. |
> | **2026-11-18** | **Template header and button variables** (sections 3b, 4.1, 5). A template send accepts optional `template.headerVariables` (text-header `{{n}}` values) and `template.buttonVariables` (one value per dynamic URL button), so templates with a text header or a dynamic URL button can now be sent through this API. At payload version 2, each `GET /templates` item gains `headerFormat`, `headerVariableCount` and `buttonVariableCount`. Templates with an image, video or document header still cannot be sent through this API. Additive: a send without the new fields behaves as before. |
> | **2026-11-18** | **Sender attribution** (sections 3b, 4, 4.3, 9.1). `POST /messages` accepts an optional `sender {externalId, displayName, avatarUrl?}` (JSON body and multipart `payload`) naming the person on your side who wrote the message. It is stored on the message only: the customer receives exactly the same text, and the send stays an API send (`senderId` `apikey:<id>`, `message.outbound` `source` `api`). At payload version 2, `MessageItem` (history, single message, comment, `message.inbound` / `message.outbound`) gains `sender {type, externalId?, displayName?, avatarUrl?, userId?}`. `senderName`, `senderAvatarUrl` and `senderType` are unchanged at every version. At payload version 2 (`X-Fx-Api-Version: 2`) a malformed `sender` answers `422 invalid_request`; at version 1 (the default) a malformed `sender` is ignored exactly as before, so no existing caller can start receiving a 422 from it. A send without `sender` behaves as before. |
> | **2026-11-18** | **Window state and refusal details, version 2 only** (sections 3b, 6, 9.1, 10). At payload version 2 (`X-Fx-Api-Version: 2`, or an endpoint with `payloadVersion: 2`) `ThreadItem` gains `windowOpen`, `allowedSendTypes`, `windowReason` and `windows[]` (one entry per channel identity of the contact, so each WhatsApp number has its own window); the message history gains `window`; and the window refusals (`409 csw_window_closed` / `messaging_window_closed`) gain `details {channelId, windowExpiresAt, allowedSendTypes, reason}`. Status codes, `code` and `message` are unchanged at every version; version 1 bodies are unchanged byte for byte. |
> | **2026-11-18** | **Payload versions** (sections 3b, 7, 10). A webhook endpoint can carry an optional `payloadVersion` (integer, set on `POST /webhooks` or `PATCH /webhooks/{id}`), and any `/api/v1/omnichannel/*` request can send an optional `X-Fx-Api-Version` header. Leaving both out keeps version 1: every webhook body and response stays exactly as it is today. New fields on an existing event or response will only ever appear at a higher version. Version 2 currently adds one key, `payloadVersion`, on the webhook endpoint item. An unknown version answers `422 invalid_request`. Non-breaking: nothing changes for an integration that does not opt in. |
> | **2026-11-05** | **Request body size limit** (sections 3a, 10). Every request body under your API key is limited: 256 KiB, and `POST /messages` as multipart up to the largest media limit (100 MiB) plus 1 MiB. A larger body answers `422 invalid_request` ("Request body is too large."). A multipart send takes exactly one `file` part and one `payload` part, with at most 5 form fields; more answers `422 invalid_request`. |
> | **2026-11-05** | **Send body size** (section 4). A JSON body larger than 256 KiB on `POST /messages` answers `422 invalid_request` ("Request body is too large."). Nothing else changes. |
> | **2026-11-05** | **Erase call log** (section 6a, Erase a contact). The log of the erase call shows `phone:<erased>` in place of the number. Additive: no API field changes. |
> | **2026-11-05** | **Media fetch retry** (section 8). `GET /omnichannel/media/{messageId}` answers `503` with a `Retry-After: 5` header and the plain body `{"detail": "The file is temporarily unavailable. Please try again."}` when the file cannot be read from storage for a moment; fetch again after the wait. A missing file is still `404`. Other contract details are unchanged. |
> | **2026-11-05** | **Busy answer** (error table): a request that waits too long for another change to the same record answers `503 busy_try_again` with `Retry-After`; the request may or may not have been applied; retry after `Retry-After` (for a send, always retry with the same `Idempotency-Key`: a send that was already stored is returned, not sent again). |
> | **2026-11-05** | **Provider message id** (sections 9.1 and 9.2): `externalMessageId` is `null`, never an empty string, when the channel accepted a send without returning an id. |
> | **2026-11-04** | **Erase a contact** (sections 6a, 7, 10). New `DELETE /contacts/{identifier}` erases one contact of the key's workspace with its messages and files, and answers what was erased. New opt-in webhook event contact.erased tells your endpoints. A later message from the same number starts a new contact. |
> | **2026-11-04** | **Idempotency in-flight hold** (section 4). A duplicate of a send still in flight answers 409 for at most 5 minutes; a completed send still replays for 24 h. |
> | **2026-11-04** | **Meta pricing per message** (sections 7, 9.1, 9.3). `message.status` data and the default `MessageItem` now carry `pricing` (`billable`, `pricingModel`, `category`, `type`), or `null` when Meta has not reported it; older messages answer `null`, as do inbound ones. `?format=rio` is unchanged. `GET /templates` already returns each template's `category`. |
> | **2026-11-04** | **Meta rate-limit retry** (section 10, section 6a). A WhatsApp send that Meta rate limits (HTTP 429, or Meta code `130429`, `131056`, `80007`, `4`, `17`, `32`, `613`) is retried by the platform after 15, 60, 180 and 600 seconds (plus up to 20% jitter, longer when Meta sends a `Retry-After`), at most 4 retries. When they run out the message ends `failed` with Meta's code and one `failed` status event goes out. `131048` (spam rate limit) is never retried. `POST /contacts/{id}/read` and a reaction send answer `429 meta_rate_limited` with a `Retry-After` header instead of a generic refusal. |
> | **2026-11-04** | **Developer Logs body capture** (section 13.3). A request or response body that is over the capture limit, or JSON that does not parse, is now shown as a note with its size and is never stored as raw text. Additive: no API field changes. |
> | **2026-11-04** | **Workflows and business hours under the API key** (sections 6c, 6d, 10). New routes under `/workflows` (catalog, create, list, get, edit, archive, validate, publish, unpublish, active, versions, runs, run for one contact) and `/business-hours` (get, put), all scoped to the key's workspace. New error codes `node_not_allowed`, `invalid_definition`, `workflow_not_runnable` and `edit_conflict`. Additive and not breaking: no existing route, field or code changes. |
> | **2026-11-03** | **Corrections: voice, interactive replies, endpoint re-enable** (sections 4.2, 7, 9.1, 9.2, 10). `voice` accepts ogg and browser webm (`audio/webm`, `video/webm`) and is always sent as ogg/opus; `audio` takes no webm. The send call no longer lists `422 transcode_failed`: a voice note that cannot be converted ends as `message.status` `FAILED`. `INTERACTIVE_REPLY` and `BUTTON` (a template quick-reply tap, no `payload`) are listed in `messageType`, and in the `?format=rio` notes the tapped title is `text`. Endpoint `status`, `consecutiveFailures` and `disabledReason` are documented, with the reset on success, the re-enable and no queue or replay while not `ACTIVE`. |
> | **2026-11-03** | **Reply to a message: `replyToMessageId` on send** (sections 4, 4.3, 10). `POST /messages` accepts an optional `replyToMessageId`, the `id` of a message in the same conversation, so the new message is sent as a reply to it. It works on every message type except `reaction`, in the JSON body and in the multipart `payload`. The created message shows `replyTo` in history reads. Non-breaking: a send without the field behaves as before. New error `422 reply_channel_mismatch`. |
> | **2026-11-02** | **Webhook delivery deadline** (section 7). One delivery attempt waits at most 10 seconds in total, then counts as a failed attempt. Only the status code decides success; the response body is not used, so answer `2xx` quickly and do the work afterwards. No field changes. |
> | **2026-11-02** | **Per-key request limits** (section 3a, section 10). Each API key may have at most 10 requests in progress and 600 started per minute. Over either limit the answer is `429 rate_limited` with the message "Too many requests for this key." and a `Retry-After` header in seconds. Wait that long and retry. Other contract details are unchanged. |
> | **2026-11-02** | **Revoking a key and pausing an endpoint** (section 7, section 10). An endpoint belongs to the key that last changed it. When staff revoke a key they may also pause the endpoints it owns, and `disabledReason` says the key was revoked. Resume one with `POST /webhooks/{id}/enable` using another live key. A pause set by staff cannot be undone with a key: enable, PATCH, rotate and DELETE answer `409 endpoint_paused_by_staff`. While a workspace is trashed, its tenant is suspended or the service is off, no event is queued and those events are not sent later. No field changes, but some calls that answered `200` or `204` now answer `409`, including on an endpoint a key disabled before this date, which reads as a staff pause until staff resume it. |
> | **2026-11-02** | **Breaking: `channel_required` on send, one callback for all channels** (sections 2, 4, 5, 5a, 7, 10). A `POST /messages` or `GET /templates` with no `channelId` now answers `422 channel_required` when the workspace has more than one active WhatsApp channel, or no active WhatsApp channel and more than one other active channel. Nothing is sent, and the same `Idempotency-Key` can be retried with `channelId`. `isDefault` is `false` on every channel in that case. This is breaking for an integration that omits `channelId`: connecting a second WhatsApp number makes its sends start getting `422`, so pass `channelId` on every send (message events carry it). One active WhatsApp channel plus web chat, Messenger or Instagram keeps sending on WhatsApp. A reaction goes out on the channel of the message it reacts to. `POST /webhooks` now registers a callback that covers every channel of the workspace, including channels connected later; its `channelId` reads `null`, `contact.updated` can carry `channelId: null`, and registering with no active channel answers `409 no_active_channel`. Existing endpoints keep their `channelId` and are not converted. |
> | **2026-11-01** | **Channel `status: "ERROR"`** (§5a). The channel list can now return `ERROR` when the channel's WhatsApp access token no longer works, within about 6 hours. `isActive` is unchanged, so an `ERROR` channel can show `isActive: true`. A send to it is still accepted, and delivery fails until an admin replaces the token. Inbound is not affected. No new error code, webhook or event. |
> | **2026-11-01** | **Media fetch limits** (`POST /messages`, section 4.2). A media URL fetch has a total limit of 60 seconds (`422 media_fetch_failed`), a response declaring over 100 MB is refused as `422 oversize` before its body is read, compressed responses are refused, and a send over the fetch limit (4 at once in a server process, 2 per tenant) answers `429 media_fetch_busy` (safe to retry shortly with the same `Idempotency-Key`). Nothing is sent in any of these cases. Other contract details are unchanged. |
> | **2026-11-01** | **Mark a contact read** (`POST /contacts/{identifier}/read`, section 6a). Resets `unreadCount` and sends a WhatsApp read receipt per channel; each receipt answers `sent`, `already_sent`, `failed`, `channel_unavailable` or `not_supported`. Only this route sends a read receipt. Additive: no existing shape changes. |
> | **2026-11-01** | **`GET /api/v1/omnichannel/channels`** (§5a). Lists the channels your API key can send on, so you can map a `channelId` to a number. Each item carries `isDefault`, the channel `POST /messages` uses when `channelId` is omitted. Also, an API key now stops working while its tenant is suspended or archived or the key's workspace is trashed (`403 service_not_enabled`, see §3 and §10), and works again once restored. |
> | **2026-11-01** | **`message.outbound` webhook event + sender-side `message.status`** (§7). New opt-in event type `message.outbound` fires once for every message Foundryx sends on your channel, whichever path created it (your `POST /messages`, a workflow, an inbox agent, a broadcast); `data` is `{ message, contact, source }` and `source` says which path. Separately, `message.status` now also fires for `SENT` (Meta accepted the send) and `FAILED` (a synchronous send failure), not only for `DELIVERED`/`READ`/receipt-driven `FAILED`; **existing `message.status` subscribers receive these new deliveries with no opt-in**, so make sure your handler accepts `SENT` and does not move a status backward. Non-breaking for a consumer that does not subscribe to `message.outbound` - every existing field and event keeps its meaning. |
> | **2026-09-09** | **Web chat widget section + `visitorProfile`** (plan 34 / A7b, review round 1). New **§12a** documents the visitor-facing widget end to end: the install snippet, allowed origins, the exact host-identity recipe `hex(HMAC-SHA256(key = widgetSecret, msg = userRef))`, `window.fxChatIdentity` / `fxWebchat.identify()`, and what a visitor can and cannot do. The `webchat:` `to` row in §4.1 now points there instead of at §12 (the agent-facing embed, which uses a different secret and a different HMAC input). `ThreadItem`/`ContactObject` gain **`visitorProfile`** (§9.1/9.2) - the `{name?, email?, phone?}` a visitor typed into the pre-chat form, UNVERIFIED and deliberately NOT written onto the contact's own `phone`/`email` (those are matching keys); `null` on every channel type but `WEBCHAT`. Non-breaking - no existing field changed meaning. |
> | **2026-09-08** | **Web chat channel** (plan 34 / A7b). `channelType` now also takes `WEBCHAT` on every contact/message shape (§9). Sending: `to` gains a `webchat:<value>` prefix (§4.1), following the identical `psid:`/`igsid:` rule - an EXISTING identity on the chosen channel only, never created. `ThreadItem`/`ContactObject` gain `visitorLastSeenAt` (§9.1/9.2) - a presence fact (the visitor's last session/message/socket-connect instant), `null` on every channel type but `WEBCHAT`. A web chat channel has **no messaging window at all** - `cswExpiresAt`, `windowExpiresAt` and `humanAgentExpiresAt` all read `null` for a web chat contact, and a send via this Gateway API is never refused for window reasons on that channel type. Non-breaking - every existing field/code keeps its exact meaning; a consumer that never uses `webchat:` and never reads `visitorLastSeenAt` sees byte-identical behaviour. |
> | **2026-09-07** | **Messenger + Instagram channels** (plan 32 / A7a). `channelType` now also takes `FACEBOOK`/`INSTAGRAM` on every contact/message shape (§9). Sending: `POST /messages` accepts an optional `channelId` selector (§4); the implicit channel choice (no `channelId`) now PREFERS an active `WHATSAPP` channel, so a workspace that connects a second channel type never re-points an existing integration's sends (§2). `to` gains three new prefixes - `psid:<id>` / `igsid:<id>` (resolve an EXISTING contact identity on the CHOSEN channel only, never create) and `id:<contactId>` (§4.1); a bare value or `phone:` is unchanged. Two new error codes (§10): `messaging_window_closed` (409, Messenger/Instagram's own re-engagement window closed - `csw_window_closed` keeps its exact WhatsApp-only meaning) and `channel_not_available_for_contact` (422, the resolved contact has no identity on the chosen channel). `ThreadItem`/`ContactObject` gain `windowExpiresAt`/`humanAgentExpiresAt` (§9.1/9.2) - the per-channel-type messaging window; `cswExpiresAt` keeps its documented WhatsApp-only meaning verbatim (reads `null` for a Messenger/Instagram contact). `MessageItem`/`MessageObject` gain `channelType` and `mediaUnavailable` (§9.1/9.2) - a Messenger/Instagram inbound attachment whose CDN link expired before Foundryx could fetch it; the message still lands, render a muted placeholder. Non-breaking - every existing field/code keeps its exact meaning; a consumer that never sets `channelId` and never uses the new `to` prefixes sees byte-identical behaviour. |
> | **2026-09-06** | **Team assignment** (plan 28). Both contact shapes gain `assignedTeamId`/`assignedTeamName` (a core Team, resolved tenant-scoped; `null` on a foreign/deleted team) - present on `GET /contacts`, `GET /contacts/{identifier}`, and the `contact` object inside `contact.updated` webhook deliveries. `PATCH /api/v1/omnichannel/contacts/{identifier}` accepts `assignedTeamId` **by id only** (never by name): alone it auto-picks a member by the team's strategy, with `assignedUserId` it sets both (the user must be a team member), `null` clears the team. Unknown/foreign/inactive team → `422 invalid_request`. `sender.teamId` on the rio message shape stays `null` (unrelated, message-level concept, out of scope). Non-breaking - existing fields are unchanged. |
> | **2026-09-05** | **Contact data model: typed custom fields, tags, and a lifecycle stage** (plan 25). Both contact shapes gain `language`, `countryCode`, `customFields` (default) / `custom_fields` (rio), `tags`, and `lifecycle` - previously `null`/`[]` rio placeholders now carry real values. `PATCH /api/v1/omnichannel/contacts/{identifier}` accepts all four for writes: `tags` REPLACES the set by NAME (auto-creating unknown names in your workspace); `lifecycle` moves the contact by stage KEY or LABEL through the workspace's lifecycle graph (409 `lifecycle_move_not_allowed` with no edge). Non-breaking - existing fields are unchanged. |
> | **2026-08-09 (b)** | **The documented shape is the DEFAULT again.** `/api/v1` read endpoints return `MessageItem`/`ThreadItem` in the envelopes this guide always described; the respond.io shape moved behind **`?format=rio`** (§6b). If you built to this guide before 2026-07-11, **you need no change at all** - your original code is correct again. Same release: self-serve **webhook registration on `/api/v1`** (§7), and the Rio contact shape gained the fields it was missing (`priority`, `unreadCount`, `lastMessagePreview`, …). |
> | **2026-08-09 (a)** | **§6 / §6a / §9 corrected to the deployed contract.** The read endpoints have returned respond.io-shaped objects since 2026-07-11; this guide still described the pre-2026-07-11 shape. §9 now documents both families and §9.3 is an old→new field map. Same release restored `timestamp` on every message and added `cswExpiresAt`, `message.payload`, `message.size`, `reactions[]` and `replyTo` to the read shapes. Webhooks (§7) are unchanged throughout. |
> | 2026-07-11 | Read endpoints reshaped for respond.io parity (**breaking**; undocumented at the time - see the row above). |


---

## 1. The big picture

Foundryx sits **between your system and Meta/WhatsApp**. You talk only to Foundryx.

```
                        ┌───────────────────────────────────────────────┐
                        │                 Foundryx Omnichannel           │
   YOUR SYSTEM          │                                               │
 ┌────────────┐  REST   │  /api/v1/omnichannel/*   ┌──────────────┐     │   Meta
 │            │────────▶│  (send, history)         │ Gateway +    │────▶│  Graph
 │  backend   │  API key│                          │ Celery/Redis │     │  API   ──▶ 📱 end user
 │            │◀────────│  outbound webhooks        │ workers      │◀────│  (WhatsApp)
 │  webhook   │  signed │  (inbound, status,        └──────────────┘     │
 │  receiver  │  POST   │   reaction, contact)            ▲               │
 └────────────┘         │                                 │ Meta webhook  │
                        │  /omnichannel/media/{id} (blobs) │               │
                        └─────────────────────────────────┼───────────────┘
                                                          Meta POSTs inbound here
```

Two directions:

* **Outbound (you → Foundryx → user):** you `POST` to the **Consumer Gateway API** (`/api/v1/omnichannel/*`) authenticated with a **workspace API key**. Foundryx queues the message and delivers it to WhatsApp. Delivery is **asynchronous** - the API returns `202 queued` immediately; the real delivery status arrives later as a webhook.
* **Inbound (user → Foundryx → you):** when the end user replies (or a status / reaction changes), Foundryx POSTs a **signed webhook** to a callback URL you registered. Your system must expose an HTTPS endpoint to receive these.

Media (images, documents, voice notes, etc.) is served from a single authed endpoint that accepts your API key.

### Two ways to integrate - pick either or both

|    | **A · Consumer Gateway API** (§2-§11) | **B · Embed the UI** (§12) |
|----|----|----|
| What | You call our REST API + receive webhooks, and **build your own chat UI** | You mount **our conversation UI** in an `<iframe>` on your page - no UI to build |
| Credential | Workspace **API key** (`fxw_live_…`), server-to-server | Short-lived **embed access token**, minted per-agent in the browser from a signed assertion (the API key never touches the browser) |
| Best for | Full control, custom UX, bots/automation | Drop a live WhatsApp thread onto a record page (e.g. a CRM lead) in minutes |
| You build | Outbound client + webhook receiver + your own UI | A server-side **assertion minter** + a small **postMessage** handshake |

The two are independent and combine freely - many consumers automate sends via the API **and** embed the UI for their agents. §2-§11 cover Option A. **§12 covers Option B (the iframe).**

> **Troubleshooting.** Whichever option(s) you use, every consumption is captured in the dashboard **Developers ▸ Logs** console - inbound API calls, embed sessions, outbound Meta calls, and webhook deliveries in one trace-correlated feed. When a send doesn't arrive or a token is rejected, that's where your engineer looks. See **§13**.


---

## 2. Onboarding - what has to happen before you can send

Some of these steps are done by an **operator/admin in the Foundryx dashboard** (session-authenticated UI, not the API). Your engineering only needs the two credentials that come out at the end: an **API key** and a **webhook signing secret**.

| # | Step | Who / where | You receive |
|----|----|----|----|
| 1 | Create a **Workspace** (a container for one team's numbers + inbox) | Foundryx admin, dashboard | - |
| 2 | **Connect a WhatsApp number** to the workspace via Meta **Embedded Signup** (or a manual System-User token for testing) | Foundryx admin, dashboard | An active channel |
| 3 | **Mint an API key** on the workspace | Foundryx admin, dashboard → API keys | `fxw_live_…` **(shown once)** |
| 4 | **Register your webhook callback URL(s)** on the channel | Foundryx admin, dashboard → Webhooks | `whsec_…` signing secret **(shown once)** |

After step 3 + 4 you have everything your system needs:

* **API key** `fxw_live_…` - put it in `Authorization: Bearer …` on every outbound call.
* **Signing secret** `whsec_…` - use it to verify every inbound webhook.

### What you must build on your side


1. An outbound client that calls the Gateway API with the API key.
2. An **HTTPS** webhook receiver (must be a valid public https URL - Foundryx refuses `http://`, `localhost`, `.local`, and private/loopback IPs at registration) that:
   * verifies the `X-Fx-Signature` header (§7),
   * responds `2xx` quickly (do heavy work async - Foundryx times out at 10s and retries),
   * is **idempotent** on the event `id` (retries and at-least-once delivery mean you can see the same event twice).

> A workspace must have **at least one active channel**. If none is connected, every send returns `409 no_active_channel`. A workspace CAN have more than one (WhatsApp + Messenger + Instagram) - when you don't pass an explicit `channelId` (§4), the send targets the active **WhatsApp** channel if there is exactly one, else the only active channel of any type. This means connecting a Messenger, Instagram or web chat channel never changes where an existing integration's sends go. If there is more than one active WhatsApp channel, or no active WhatsApp channel and more than one other active channel, the send is refused `422 channel_required`: nothing is sent, and you can retry with the same `Idempotency-Key` and a `channelId`. **Connecting a second WhatsApp number therefore makes an integration that omits `channelId` start getting `422`.** Pass `channelId` on every send; message events (§7) tell you the `channelId`, and `GET /channels` (§5a) lists them.


---

## 3. Authentication (Consumer Gateway API)

Every call to `/api/v1/omnichannel/*` and to the media endpoint uses your workspace API key as a Bearer token:

```
Authorization: Bearer fxw_live_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

* The key **encodes the tenant + workspace** - you never send a tenant or workspace id in the body or query. All data is scoped to the key.
* Keys are stored hashed; the plaintext is shown **once** at mint time. If lost, revoke and mint a new one.
* Errors are uniform and give away nothing: missing/malformed/unknown/revoked key → `401 invalid_api_key`. If the omnichannel service is not enabled for your tenant, your tenant is suspended or archived, or the key's workspace is trashed → `403 service_not_enabled`; the key works again once restored.

All errors on `/api/v1/*` use one envelope:

```json
{ "error": { "code": "csw_window_closed", "message": "The 24-hour window has closed - send an approved template to re-engage." } }
```


---

## 3a. Limits

Each API key is limited to **10 requests in progress at once** and **600 requests started per minute**. Over either limit the request is refused with `429` and nothing is done:

```json
{ "error": { "code": "rate_limited", "message": "Too many requests for this key." } }
```

The response carries a `Retry-After` header with the number of seconds to wait. Wait that long, then retry (for a send, always retry with the same `Idempotency-Key`: a send that was already stored is returned with `idempotencyReplay: true`, not sent again). A `503 busy_try_again` (§10) is retried the same way.

Every request body under your API key is limited: 256 KiB, and `POST /messages` as `multipart/form-data` up to the largest media limit (100 MiB) plus 1 MiB. A larger body answers `422 invalid_request` ("Request body is too large.") and nothing is done.

The limits are per key. If your integration needs more, ask support to raise the limits for a key.

`GET /omnichannel/media/{messageId}` (§8) is counted too when you call it with your API key. Over a limit it answers `429` with a `Retry-After` header and the plain body `{"detail": "Too many requests for this key."}` (not the `/api/v1` error envelope above).

## 3b. Payload versions

Every webhook body and every response shape has a **payload version**. **The default is version 1, forever, unless you opt in**: version 1 is the shapes this guide documents, byte for byte, and they never change under you. A new field on an existing event or response only ever appears in a higher version; new routes and new opt-in event types need no version.

* **Responses, per request:** send `X-Fx-Api-Version: 2` on any `/api/v1/omnichannel/*` call. No header, or `1`, is version 1.
* **Webhooks, per endpoint:** register or update the endpoint with `"payloadVersion": 2` (§7). Every delivery to that endpoint uses version 2; an endpoint without it gets version 1. Two endpoints on different versions each receive their own body for the same event, each signed over its own bytes (same event `id` and `occurredAt`).
* An unknown version (a value that is not a supported integer, such as `5`, `0`, `abc`) answers `422 invalid_request` and nothing is done; it never falls back silently.
* `?format=rio` shapes (§6b) are the same at every version.

| Version | Adds |
|----|----|
| 1 | The shapes in this guide. |
| 2 | `payloadVersion` (integer) on the webhook endpoint item (§7): the version that endpoint's deliveries use. |
| 2 | `headerFormat`, `headerVariableCount`, `buttonVariableCount` on each `GET /templates` item (§5). |
| 2 | `connectionState` on each `GET /channels` item and on the `channel.updated` event's `channel` (§5a, §7). |
| 2 | `sender` on `MessageItem` (§9.1, also `data.message` in `message.inbound` / `message.outbound`). |
| 3 | `referral` on `MessageItem` (§9.1, also `data.message` in `message.inbound`): the Meta ad the message came from, or null. |
| 3 | The `contact.referral` event (§7): sent only to endpoints on version 3 and up. |
| 4 | `statusChange` on the `contact.updated` event, and that event when a customer message reopens a closed conversation (§7). |
| 2 | Window state on `ThreadItem` (§9.1, also the `contact` in webhooks): `windowOpen`, `allowedSendTypes`, `windowReason`, `windows[]`. `window` on the message history (§6). `details` on the window refusals (§10). |

## 4. Sending messages

### `POST /api/v1/omnichannel/messages`

Sends one message. Returns `**202 Accepted**` with your durable message id - the message is *queued*, not yet delivered. Track delivery via the `message.status` webhook.

**Headers**

| Header | Required | Notes |
|----|----|----|
| `Authorization: Bearer fxw_live_…` | yes |    |
| `Content-Type: application/json` **or** `multipart/form-data` | yes | JSON for everything; multipart only to upload a media file directly (see §4.3) |
| `Idempotency-Key: <your-unique-key>` | recommended | Workspace-scoped dedup. A completed send is remembered for 24h: a replay returns the **original** message id, still `202`, with `idempotencyReplay: true`. A duplicate still in flight → `409 idempotency_in_progress`, held at most 5 minutes; after that a request that never got an answer can be retried with the same key. If the first request did complete meanwhile, the retry may send again, so look the message up first (`GET /contacts/{identifier}/messages` or the `message.outbound` webhook) before retrying after the hold. |

A JSON body larger than 256 KiB answers `422 invalid_request` ("Request body is too large.").

**Response** `202`:

```json
{ "id": "0a0d673d-…", "status": "queued", "idempotencyReplay": false }
```

`id` is **Foundryx's** durable message id (not Meta's `wamid`). Use it to correlate with `message.status` webhooks and as the target for reactions.

### 4.1 Request body by type

The JSON body always has `to` + `type`, plus one type-specific object:

```jsonc
{
  "to": "+60123456789",     // recipient - see the "to" formats table below
  "channelId": null,        // OPTIONAL - see "Choosing a channel" below
  "replyToMessageId": null, // OPTIONAL - see "Replying to a message" below
  "sender": null,           // OPTIONAL - see "Who wrote it" below
  "type": "text",           // see the table below
  "text":        { … },
  "template":    { … },
  "media":       { … },
  "interactive": { … },
  "location":    { … },
  "contacts":    [ … ],
  "reaction":    { … }
}
```

**Choosing a channel (plan 32 / A7a).** `channelId` is optional - an ACTIVE channel of your workspace. Omitted, the send targets the active **WhatsApp** channel if there is exactly one, else the only active channel of any type (§2). If more than one active WhatsApp channel exists, or no active WhatsApp channel and more than one other active channel, an omitted `channelId` is refused `422 channel_required`: nothing is sent, no message or contact is created, and the `Idempotency-Key` is not used up, so retry with the same key and a `channelId`. One active WhatsApp channel plus another channel type (web chat, Messenger or Instagram) is not ambiguous: the default stays the WhatsApp channel and the send keeps going out on it. An unknown, inactive or foreign `channelId` is a typed `422 invalid_channel` - never a silent fallback to a different channel.

**`to` formats:**

| Format | Resolves to | Notes |
|----|----|----|
| `"+60123456789"` or `"phone:+60…"` | An existing contact by phone, or creates one | Digits extracted; invalid → `422 invalid_recipient`. Meaningful on any channel type, but only WhatsApp addresses by phone - see `channel_not_available_for_contact` below. |
| `"id:<contactId>"` | An existing contact by **Foundryx** id, in your workspace | Unknown/foreign id → `422 invalid_recipient`. Never creates. |
| `"psid:<PSID>"` | An existing contact by its Messenger Page-Scoped id **on the chosen channel** | A PSID that resolves nothing on that channel → `422 invalid_recipient`. Never creates - Foundryx cannot fabricate an identity Meta will accept. |
| `"igsid:<IGSID>"` | An existing contact by its Instagram-Scoped id **on the chosen channel** | Same rule as `psid:` above. |
| `"webchat:<value>"` | An existing contact by its web chat visitor identity **on the chosen channel** (plan 34 / A7b) | `value` is the identity's own stored form - `visitor:<visitorId>` for an anonymous visitor or `host:<userRef>` once a host identity assertion has verified (**§12a**, which is where the widget, the allowed origins and the exact HMAC recipe live - NOT §12, which is the agent-facing embed and uses a different secret). Same never-creates rule as `psid:`/`igsid:` above - there is no external provider to fabricate an identity against, so a value that resolves nothing is `422 invalid_recipient`. Web chat has no other addressable identifier (no phone, no PSID) - a workspace automating replies to web chat visitors needs `id:<contactId>` or `webchat:<value>`. |

`id:` and phone are recipients, not channels: `channelId` picks the number, so `"to":"id:<contactId>"` with no `channelId` is refused `422 channel_required` in the same cases. Whichever `to` format you use, the message still goes out on the channel resolved above (`channelId` or the WhatsApp-preferred default) - if the resolved contact has no identity there (e.g. a WhatsApp-only contact addressed with an explicit Messenger `channelId`), the send is refused `422 channel_not_available_for_contact` before anything is queued.

| `type` | Body key | Window rule | Shape |
|----|----|----|----|
| `text` | `text` | free-form (24h) | `{ "body": "Hello" }` |
| `template` | `template` | **exempt** - always allowed | `{ "name": "order_update", "variables": ["Jayson","ORD0001"] }` or `{ "id": "…" }`. **WhatsApp only** - refused on a Messenger/Instagram channel (§4.1 note below). |
| `image` `video` `audio` `voice` `document` `sticker` | `media` | free-form (24h) | `{ "url": "https://…", "caption": "…", "filename": "…" }` (see §4.2/4.3) |
| `interactive` | `interactive` | free-form (24h) | buttons / list / cta_url / location_request (see §4.4) |
| `location` | `location` | free-form (24h) | `{ "latitude": 3.10, "longitude": 101.73, "name": "…", "address": "…" }` |
| `contacts` | `contacts` | free-form (24h) | `[ { "name": {...}, "phones": [...] } ]` (see §4.4) |
| `reaction` | `reaction` | free-form (24h) | `{ "messageId": "<foundryx id>", "emoji": "❤️" }` (empty emoji removes) |

> **Free-form vs template - the 24-hour window (CSW).** WhatsApp only lets you send *free-form* content within **24 hours of the user's last inbound message**. Outside that window, **only an approved template** may be sent (to re-engage). Every inbound message resets the 24h clock. If you send free-form when the window is closed you get `409 csw_window_closed`. Templates are always allowed.
>
> **Check before you send, don't probe.** `cswExpiresAt` on the contact (§6a / §9.1) is the signal: in the future ⇒ free-form is allowed; past or `null` ⇒ template only. Every inbound webhook also refreshes it. Treating the `409` as your detection mechanism turns a preventable state into a user-visible failure.
>
> **Several WhatsApp numbers in one workspace: per-number window (opt-in, 2026-11-18).** Meta keeps one 24h window per business number, but a contact is one record across all numbers of a workspace, so `cswExpiresAt` is refreshed by an inbound on ANY number. By default a free-form send on number B is accepted (`202`) while the customer only wrote to number A, and Meta then refuses it (the message ends `FAILED`, Meta code `131047`). A workspace can opt in to **per-number enforcement**: free-form on a WhatsApp number then needs an inbound on THAT number in the last 24h, otherwise the send answers `409 csw_window_closed` (same code and message as above) before anything is queued. A number the customer never wrote to counts as closed. Templates are always allowed, Messenger, Instagram and web chat are unchanged, and a contact who only uses one number behaves the same either way. The flag applies to every send path (this API, the Foundryx inbox, the embedded inbox, workflows; broadcasts send templates). Ask your Foundryx operator to switch it on; it is off unless set. Operators: the staff dashboard route `PUT /omnichannel/settings?workspaceId=<id>` with `{"strictNumberWindow": true}` (omit `workspaceId` to set the tenant default; `null` clears), or one statement for a workspace without a staff login: `INSERT INTO app_omnichannel.omnichannel_settings (id, tenant_id, workspace_id, strict_number_window) VALUES (gen_random_uuid()::text, '<tenantId>', '<workspaceId>', true) ON CONFLICT (tenant_id, workspace_id) DO UPDATE SET strict_number_window = EXCLUDED.strict_number_window;`

> **Messenger and Instagram (plan 32 / A7a) have their OWN window, not the CSW above** - `windowExpiresAt`/`humanAgentExpiresAt` on the contact (§9.1/9.2), never `cswExpiresAt` (which stays `null` for those two types). Free-form is allowed for 24h after the person's last message the same way; there is **no template re-engagement** for Messenger/Instagram (out of scope for this integration - message templates exist for WhatsApp only). A send from THIS Gateway API outside that window is always refused `409 messaging_window_closed` (a distinct code from `csw_window_closed` - it never changes meaning) - the Gateway is automation by construction, so it can never use the human-agent 7-day extension a live agent gets in the Foundryx inbox.
>
> **Web chat (plan 34 / A7b) has NO messaging window at all.** `cswExpiresAt`, `windowExpiresAt` and `humanAgentExpiresAt` all read `null` for a web chat contact - there is no external provider and no re-engagement rule to encode, so a free-form send to a web chat contact is never refused for window reasons, no matter how long ago the visitor last messaged. `visitorLastSeenAt` (§9.1/9.2) tells you whether the visitor is likely still around, but it is a presence fact, not an authorization gate - sending to a visitor who left twelve days ago is not an error, it is a message that will be waiting for them when they return.

#### Text

```bash
curl -X POST https://YOUR-FOUNDRYX-HOST/api/v1/omnichannel/messages \
  -H "Authorization: Bearer fxw_live_…" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: order-4821-confirm" \
  -d '{ "to": "+60123456789", "type": "text", "text": { "body": "Hi Jayson, your order is on the way." } }'
```

#### Template (re-engage outside the 24h window)

`variables` fill the body placeholders `{{1}}, {{2}}, …` in order. List your approved templates with `GET /templates` (§5).

A template with a text header that has a placeholder also needs `headerVariables` (in order), and one with a dynamic URL button needs `buttonVariables` (one value per such button, in button order): `{ "name": "quote_ready", "variables": ["Jayson", "Q-1"], "headerVariables": ["#88"], "buttonVariables": ["Q-1"] }`. A missing or extra value answers `422 send_rejected` and nothing is sent. `GET /templates` at payload version 2 tells you how many each template needs (§5). Templates with an image, video or document header cannot be sent through this API.

```json
{ "to": "+60123456789", "type": "template",
  "template": { "name": "order_update", "variables": ["Jayson", "ORD0001"] } }
```

#### Reaction

Reactions target **Foundryx's** message id - the `id` from a send response, a `MessageObject.messageId` from history (§9.1), or a `MessageItem.id` from a webhook (§9.2). Never Meta's wamid. Empty `emoji` removes the reaction. Sending a reaction is WhatsApp only: a reaction to a message on another channel type, or on a channel that is paused or disconnected, is refused with a `422` and nothing is sent.

```json
{ "to": "+60123456789", "type": "reaction",
  "reaction": { "messageId": "8dbc5265-…", "emoji": "👍" } }
```

#### Replying to a message

Add `replyToMessageId` (string, optional) to quote an earlier message of the same conversation. Use the `id` from a send response, a `MessageItem.id` (§9.1), or a `MessageObject.messageId` (§9.2). It works on text, template, media (JSON or multipart), interactive, location and contacts sends.

```json
{ "to": "+60123456789", "type": "text",
  "text": { "body": "Yes, it ships today." }, "replyToMessageId": "8dbc5265-…" }
```

* The quoted message must belong to the contact you are sending to. An unknown id, a message of another contact, workspace or tenant, and an internal note all get the same `422 invalid_request` with "The message you are replying to was not found." So does an id that is not 1 to 64 letters, digits, hyphens or underscores, and a reply to a phone number that has no contact yet. Nothing is sent and nothing is written: no contact, message or event is created. The recipient is checked first: if `to` is refused, the answer is the same as for a send without `replyToMessageId`.
* `replyToMessageId` together with `type: "reaction"` is refused `422 invalid_request` ("replyToMessageId cannot be used with a reaction."). A value that is not a string is `422 invalid_request` as well.
* The channel is resolved first, exactly as in "Choosing a channel" above (`channel_required` and `invalid_channel` are unchanged). If the quoted message was sent on a different channel than the one resolved, the send is refused `422 reply_channel_mismatch` ("The quoted message was sent on another channel. Pass the quoted message's channelId to reply on that number."). A reply never moves to another channel by itself. A quoted message that has no channel is accepted.
* On success the new message carries `replyTo` in history reads, in both shapes (§9.1 `replyTo`, §9.2 `replyTo`). On WhatsApp the quote is also sent to the provider; if the quoted message has no provider id, the message is sent without a quote and still shows `replyTo`.
* `Idempotency-Key` alone identifies a send: a repeat with the same key replays the first result whatever its `replyToMessageId`. A refused send does not use up the key.
* `message.outbound` and `message.status` events are unchanged. Provider acceptance of a quote has not been confirmed for every message type (templates in particular); if the provider refuses the send, it arrives as a `message.status` of `FAILED`.

### 4.2 Media by URL

Give a public **https** URL; Foundryx fetches the bytes, validates them, and uploads to WhatsApp (a bare Meta link is never forwarded).

```json
{ "to": "+60123456789", "type": "image",
  "media": { "url": "https://cdn.example.com/receipt.png", "caption": "Your receipt" } }
```

The URL is SSRF-guarded: **https only**, no redirects, no private/loopback/reserved hosts. Fetch problems → `422 invalid_media_url` / `422 media_fetch_failed` / `422 oversize`. The whole fetch (connect, headers and body) must finish within **60 seconds**, otherwise `422 media_fetch_failed` and nothing is sent. A response that declares a size over 100 MB is refused as `422 oversize` before its body is read. The fetch asks for an uncompressed body, and a compressed response is refused as `422 media_fetch_failed`. Each server process runs only a few media fetches at once (4 at once, and 2 per tenant): a send over that limit answers `429 media_fetch_busy`, nothing is sent, and it is safe to retry shortly with the same `Idempotency-Key`.

**Size ceilings & accepted MIME types** (Meta's fixed limits):

| Kind | Max size | Accepted types |
|----|----|----|
| image | 5 MB | jpeg, png |
| video | 16 MB | mp4, 3gpp |
| audio | 16 MB | aac, mpeg, mp4, amr, ogg |
| voice | 16 MB | ogg, and webm as a browser records it (`audio/webm` or `video/webm`) |
| document | 100 MB | pdf, zip, docx, xlsx, pptx, text/plain |
| sticker | 500 KB | webp |

Bad size/type → `422 oversize` / `422 unsupported_media`. The send call answers `202` once the file passes the type and size checks. Every voice note is sent to the customer as ogg/opus with one channel, whatever you uploaded. A voice note that cannot be converted fails later: the message ends with `message.status` `FAILED`, not a `422` on the send. `audio` does not take webm.

### 4.3 Media by direct upload (multipart)

When you have the file itself (not a URL), send `multipart/form-data` with two parts: `file` (the binary) and `payload` (a JSON string).

```bash
curl -X POST https://YOUR-FOUNDRYX-HOST/api/v1/omnichannel/messages \
  -H "Authorization: Bearer fxw_live_…" \
  -F 'file=@/path/receipt.pdf;type=application/pdf' \
  -F 'payload={"to":"+60123456789","type":"document","media":{"filename":"receipt.pdf","caption":"Your receipt"}}'
```

The send takes exactly one `file` part and one `payload` part, with at most 5 further form fields besides the file (the `payload` part counts as one of them; the file part does not). Missing either part, a second file part or more fields → `422 invalid_request`.

The `payload` JSON also accepts `replyToMessageId` (string) with the rules in §4 "Replying to a message"; a non-string value is `422 invalid_request`. It also accepts `sender` with the rules in §4 "Who wrote it".

### Who wrote it - `sender` (optional)

`sender` names the person on your side who wrote the message, for your own records and your other screens:

```jsonc
"sender": {
  "externalId": "ecohub:user-42",   // required, 1-128 chars of A-Z a-z 0-9 . _ : @ -
  "displayName": "Aisyah Lim",      // required, 1-120 chars after trimming spaces
  "avatarUrl": "https://…/a.png"    // optional, https only, at most 2048 chars
}
```

* The customer never sees it: the text or caption sent is exactly the same with or without `sender`.
* The send stays an API send: `senderId` is still `apikey:<id>`, `senderName` stays `null`, and `message.outbound` still says `source: "api"`.
* It is read back as `MessageItem.sender` at payload version 2 (§3b, §9.1): `{"type": "API", "externalId", "displayName", "avatarUrl"}`.
* It is accepted on every send type that creates a message (text, template, media, interactive, location, contacts); a reaction creates no message and ignores it.
* With `X-Fx-Api-Version: 2`, a malformed `sender` answers `422 invalid_request` and nothing is sent. At version 1 (no header, or `1`) a malformed `sender` is ignored, exactly as before this key existed: the message is sent without attribution and no new error is possible. A well-formed `sender` is stored at either version. Leaving it out keeps today's behaviour.

### 4.4 Interactive, location, contacts

**Interactive** (`interactive` object) - `kind` is one of `buttons`, `list`, `cta_url`, `location_request`:

```jsonc
// Reply buttons (1-3, titles ≤ 20 chars, unique ids)
{ "to":"+6012…", "type":"interactive", "interactive": {
    "kind": "buttons",
    "body": "Pick a slot",            // required, ≤ 1024
    "footer": "Reply anytime",        // optional, ≤ 60
    "buttons": [ { "id":"am", "title":"Morning" }, { "id":"pm", "title":"Afternoon" } ]
} }

// List (≤ 10 rows total; row title ≤ 24, description ≤ 72)
{ "kind":"list", "body":"Menu", "button":"View",
  "sections":[ { "title":"Mains", "rows":[ { "id":"n1","title":"Nasi Lemak","description":"…" } ] } ] }

// Call-to-action URL
{ "kind":"cta_url", "body":"See details", "cta": { "displayText":"Open", "url":"https://…" } }
```

A `header` is optional: `{ "type":"text", "text":"…" }` (≤60) or a media header `{ "type":"image|video|document", "url":"https://…", "filename":"…" }` (URL is SSRF-fetched like §4.2). Invalid shapes → `422 invalid_request`.

**Location:**

```json
{ "to":"+6012…", "type":"location",
  "location": { "latitude": 3.1026, "longitude": 101.7333, "name":"Office", "address":"…" } }
```

`latitude` ∈ \[-90,90\], `longitude` ∈ \[-180,180\] (`lat`/`lng` accepted too).

**Contacts:**

```json
{ "to":"+6012…", "type":"contacts",
  "contacts": [ { "name": { "formatted_name":"Kay", "first_name":"Kay" },
                 "phones": [ { "phone":"+60123456789", "type":"CELL" } ] } ] }
```

Each contact needs a name and ≥1 phone. Phone `type` ∈ `CELL|HOME|WORK|MAIN|IPHONE`.


---

## 5. Listing approved templates

### `GET /api/v1/omnichannel/templates`

Only **APPROVED** templates on the workspace's active channel. When the workspace has more than one active WhatsApp channel (the same cases as `422 channel_required` in §4), pass `channelId`; without it the call answers `422 channel_required`.

```json
{ "data": [
  { "id": "…", "name": "order_update", "language": "en_US",
    "category": "UTILITY", "bodyText": "Hi {{1}}, there is update on your order {{2}}",
    "variableCount": 2 }
] }
```

Use `name` (or `id`) + fill `variableCount` values in `template.variables` when sending (§4.1).

**Payload version 2 (§3b):** each item also carries `headerFormat` (`null` | `TEXT` | `IMAGE` | `VIDEO` | `DOCUMENT`), `headerVariableCount` (values for `template.headerVariables`) and `buttonVariableCount` (values for `template.buttonVariables`). Templates are authored + submitted to Meta by the Foundryx admin in the dashboard; you only consume the approved ones.


---

## 5a. Listing channels

### `GET /api/v1/omnichannel/channels`

The channels of your API key's workspace, oldest first. No pagination (a workspace has only a handful).

```json
{ "data": [
  { "id": "…", "channelType": "WHATSAPP", "name": "Support", "status": "ACTIVE",
    "isActive": true, "isDefault": true,
    "displayPhoneNumber": "+60 11-111 0000", "verifiedName": "Example Co",
    "createdAt": "2026-01-01T00:00:00Z" }
] }
```

| Field | Notes |
|----|----|
| `id` | Pass as `channelId` on `POST /messages` (§4). |
| `channelType` | `WHATSAPP`, `FACEBOOK`, `INSTAGRAM` or `WEBCHAT`. |
| `name` | A free-text label set by the workspace. It is `WhatsApp channel` when the channel has no label beyond the provider's internal number id. |
| `status` | `ACTIVE`, `PENDING`, `INACTIVE` or `ERROR`. `ERROR` means the channel's WhatsApp access token no longer works (see below). |
| `isActive` | `false` for a paused channel, which is still listed with its real `status`, so you can see a number that stopped working. A disconnected channel leaves the list. |
| `isDefault` | `true` on exactly the channel `POST /messages` uses when you omit `channelId`; `false` on the rest. When no channel is active, none is default, and when there is more than one active WhatsApp channel (or no active WhatsApp channel and more than one other active channel) there is none: `isDefault` is `false` on every channel, because omitting `channelId` is refused `422 channel_required` (§4). |
| `displayPhoneNumber` | The number as shown to people; `null` on channels with no phone number or whose number is not available yet. |
| `verifiedName` | The business name verified by Meta; `null` until the channel's details sync, and on channels that have none. |
| `createdAt` | When the channel was added, ISO-8601 UTC (`Z`). The list is ordered by it, oldest first. |
| `connectionState` | Payload version 2 only (§3b). `CONNECTED`; `NEEDS_RECONNECT` (the `ERROR` status: the token stopped working, an admin must reconnect); `PAUSED` (`isActive` false); `DISCONNECTED` (only seen in the `channel.updated` event, since a disconnected channel leaves this list). |

**A channel in `ERROR`.** The platform sets `ERROR` within about 6 hours of the channel's WhatsApp access token no longer working. `isActive` is unchanged by it, so an `ERROR` channel can show `isActive: true`. `POST /messages` does not refuse a send on it: the send is accepted as usual, but delivery fails until an admin replaces the token, so the message can end as `FAILED` (reported as in §7, `message.status`). Inbound messages are not affected. The status returns to `ACTIVE` (or `INACTIVE` for a paused channel) once the token is replaced or works again. Treat `ERROR` as "tell the operator"; you need not stop sending. There is no separate error code for it; subscribe to the opt-in `channel.updated` event (§7) to be told when it happens.

Without `channelId`, `POST /messages` uses the default channel when there is one, even if the contact last wrote on another number. The one exception is a reaction, which goes out on the channel of the message it reacts to. A `channelId` on a reaction is still checked, so an unknown, inactive or foreign one is `422 invalid_channel`, but a valid one naming another channel does not move it. A reaction is refused if the message's channel is paused or disconnected.

An API key works only while its tenant is active and its workspace is not trashed. Otherwise the gateway routes answer `403 service_not_enabled` (§10), and the media route (§8) refuses with its own `403` body. The key works again once the tenant or workspace is restored.


---

## 6. Fetching a contact's message history

### `GET /api/v1/omnichannel/contacts/{identifier}/messages`

Full-fidelity history for one contact - **every message type** (text, media, interactive, location, contacts, template, replies). Read-only (does **not** mark the thread read).

A **reaction is never its own message** - don't page history looking for one. It appears as `reactions[]` on the message it targets (§9.1).

> **Shape history - read if you integrated between 2026-07-11 and 2026-08-09.** For that window these endpoints returned respond.io-shaped objects instead of the shapes below, which broke consumers built to this guide. **The documented shape is the default again.** The respond.io shape is still available, deliberately, via **`?format=rio`** (§6b) - nothing that adopted it is stranded. §9.3 maps the two field-by-field.

**Query params**

| Param | Default | Notes |
|----|----|----|
| `limit` | 50 | 1-200 |
| `before` | - | a message id; page further **back** into history |
| `format` | `guide` | `guide` (this shape) or `rio` (respond.io - §6b) |

**Response** - `MessageItem[]` (§9.1), always **oldest → newest**:

```json
{
  "contactId": "b2ad5218-…",
  "data": [ /* MessageItem - see §9.1 */ ],
  "nextBefore": "0a0d673d-…"   // pass back as ?before= to page deeper; null at the oldest page
}
```

`nextBefore` is the oldest id on the page, and is `null` once a page comes back short (fewer rows than `limit`) - that's the beginning of the thread.

**Payload version 2 (§3b):** the response also carries `window`, the window of the contact's current channel in the same form as one `ThreadItem.windows[]` entry (§9.1): `{channelId, channelType, windowOpen, windowExpiresAt, humanAgentExpiresAt, allowedSendTypes}`, or `null` when the contact has no channel yet. Absent at version 1 and on `?format=rio`.

Contact not in your workspace → `404 contact_not_found`.

`{identifier}` is the polymorphic form from §6a (`phone:+60…`, `id:<uuid>`, or a bare id). You typically discover a contact id from the `message.inbound` webhook (`data.contact.id`).

### Ordering a merged history

Every message carries `createdAt` (ISO-8601 Z), inbound and outbound alike - order on it when merging history across several of a contact's numbers. (In the `rio` shape the equivalent is the epoch-second `timestamp`; **don't** order on `status[].timestamp`, which is receipt-driven and always empty for inbound.)

---

---

## 6a. Contacts & conversations

These endpoints let you read and manage contacts (threads) directly, respond.io-style.

### The `{identifier}` convention

Anywhere a contact is addressed you may use a **polymorphic identifier**:

| Form | Example | Meaning |
|----|----|----|
| `phone:<e164>` | `phone:+60123456789` | look up by phone within your workspace |
| `id:<uuid>` | `id:b2ad5218-…` | Foundryx contact id |
| bare id | `b2ad5218-…` | same as `id:` |

A miss (or a contact in another workspace) → `404 contact_not_found`.

### List contacts - `GET /api/v1/omnichannel/contacts`

Query params: `status` (`OPEN|SNOOZED|CLOSED`), `assignee` (`all|unassigned`), `priority` (`LOW|MEDIUM|HIGH|URGENT`), `search` (name / phone / message body), `updatedSince`, `channelId`, `page` (0-based), `pageSize` (1-200).

* `updatedSince` (optional, 2026-11-18): an ISO 8601 instant such as `2026-11-18T00:00:00Z`; only contacts changed after it are listed (a message in or out, a profile edit, a status change). An instant without an offset is read as UTC. A value that is not a timestamp answers `422 invalid_request`. Use it to reconcile after an outage: keep the time of your last successful sync and list what changed since.
* `channelId` (optional, 2026-11-18): only contacts with an identity on that channel (a number they wrote to, or that knows them). The channel must be a channel of your workspace (active or paused); any other id answers `404 channel_not_found`, the same answer `GET /templates?channelId=` gives.
* Both combine with each other and with the filters above, and work with `?format=rio` (the `next`/`previous` links keep them). Without them the response is exactly as before.

```json
{ "data": [ /* ThreadItem - see §9.1 */ ], "total": 42, "page": 0, "pageSize": 50 }
```

Filter values and the returned `status` are both **uppercase** here. (Under `?format=rio` the envelope is `{items, pagination}` and the echoed `status` is lowercase - respond.io's convention. See §6b.)

### Get a contact - `GET /api/v1/omnichannel/contacts/{identifier}`

Returns one `ThreadItem` (§9.1). `GET …/contacts/phone:+60123456789` works too.

### Update a contact - `PATCH /api/v1/omnichannel/contacts/{identifier}`

Partial - only fields you send change. Send `assignedUserId` as `null` to unassign. Send `customFields` as `null` (the whole value, not an object) to clear EVERY registered field's value at once, or as an object with one key set to `null` to clear just that key; omit `customFields` entirely to leave it unchanged.

```json
{ "firstName": "Jayson", "lastName": "Teh",
  "priority": "HIGH", "assignedUserId": "…", "assignedTeamId": "…",
  "customFields": { "orderId": "ORD0001" },
  "language": "en-US", "countryCode": "MY",
  "tags": ["VIP", "Wholesale"], "lifecycle": "hot_lead" }
```

Assign a conversation to an agent by setting `assignedUserId`; unassign by sending it as `null`. Unknown assignee → `422 invalid_request`.

* **`assignedTeamId`** - a **core Team id, by ID only** (never by name - a team is never auto-created from this API). Assign the conversation to a team by sending its id; unassign the team by sending `null` (this keeps the current `assignedUserId` untouched). An unknown, foreign, or inactive team id → `422 invalid_request` with `details: {"assignedTeamId": "Team not found or inactive."}`. The four ways `assignedTeamId` and `assignedUserId` interact in one PATCH:
  * `assignedTeamId` alone → the conversation is assigned to the team and a member is picked automatically by that team's strategy (round robin / least open); a team with no eligible member is still a success (`assignedUserId` stays `null` - "Team Unassigned").
  * `assignedTeamId` **and** `assignedUserId` together → both are set directly (no automatic pick) - but the user MUST be a member of that team, else `422 invalid_request` with `details: {"assignedUserId": "User is not a member of this team."}`.
  * `assignedTeamId` **and** `assignedUserId: null` → the team is set, the user is cleared (Team Unassigned).
  * `assignedUserId` alone (no `assignedTeamId`) → the user is set; if they are not a member of the conversation's CURRENTLY assigned team, the team is cleared too.
* **`language`** - a BCP-47 tag (≤ 16 characters). **`countryCode`** - an ISO-3166 alpha-2 code (case-insensitive on write, always upper-cased on read). Either 422s if malformed.
* **`customFields`** - values are validated against your workspace's custom-field registry (configured in the Foundryx dashboard): unknown key or a value that fails its field's type → `422 invalid_request` with `details` keyed `customFields.<key>`, and **nothing is written**. Send the whole `customFields` value as `null` to clear EVERY registered field's value at once (each cleared key appears in the webhook's `contact.updated` diff and the next `GET` shows `customFields: {}`); send an object with one key set to `null` to clear just that key (partial merge - other keys untouched); keys you omit are left unchanged.
* **`tags`** - a list of tag **names**, and **REPLACES the whole set** (not a merge). An unknown name is auto-created in your workspace (so you never need a separate "create tag" call first). `null` clears every tag.
* **`lifecycle`** - your workspace's lifecycle is a small pipeline of stages (e.g. New Lead → Hot Lead → Payment → Customer/Cold Lead, configurable in the dashboard). Send either the stage's **key** (e.g. `"hot_lead"`) or its display **label** (e.g. `"🔥 Hot Lead"`, emoji included) to move the contact there. A value matching no stage in your workspace → `422 invalid_request` with `details: {"lifecycle": "Unknown lifecycle stage."}`. A value that IS a real stage but has no path from the contact's *current* stage (e.g. the contact already won or lost) → `409 lifecycle_move_not_allowed`. `lifecycle` cannot be sent as `null` (there is always a current stage) - omit it to leave the contact where it is.
* **All of the above apply atomically.** If any part of the payload fails validation (a bad `customFields` value, an unknown `lifecycle`, a blocked move), the **entire PATCH is rejected and nothing is written** - not even a `tags` name that would otherwise have been auto-created.

The **request** body uses the field names above; the **response** is the updated `ThreadItem` (§9.1), so a write echoes exactly what the matching `GET` returns.

### Get a single message - `GET /api/v1/omnichannel/contacts/{identifier}/messages/{messageId}`

Returns one `MessageItem` (§9.1), full fidelity. Not on this contact → `404 message_not_found`.

### Open / close a conversation

* `POST /api/v1/omnichannel/contacts/{identifier}/conversation/open`  → status `OPEN`
* `POST /api/v1/omnichannel/contacts/{identifier}/conversation/close` → status `CLOSED`

Both return the updated `ThreadItem`.

### Tags and lifecycle stages

| Call | Body | Success |
|----|----|----|
| `GET /api/v1/omnichannel/contact-tags` | - | `200 {"data":[{"id","name","color","emoji"}]}`, sorted by name |
| `POST /api/v1/omnichannel/contact-tags` | `{"name","color"?,"emoji"?}` | `201` the new tag; `200` the existing one when the name exists, letter case ignored |
| `GET /api/v1/omnichannel/lifecycle-stages` | - | `200 {"data":[{"id","key","label","color","sortOrder"}]}` |
| `POST /api/v1/omnichannel/contacts/{identifier}/tags` | `{"add":["VIP"],"remove":["Cold"]}` (names, 20 each at most) | `200` the contact |

* Use add and remove for one-at-a-time changes. `PATCH` with `tags` replaces the whole set, so it can drop a tag an automation added a moment ago.
* An unknown name in `add` is created; one in `remove` is ignored. A call that changes nothing sends no event and starts no automation.
* The stage is changed with `PATCH /contacts/{identifier}` `{"lifecycle":"<key>"}`, as before.
* A change starts the workspace's tag and lifecycle automations once, and `contact.updated` carries `contact.tags` and `contact.lifecycle`.

### Changes your app made - `POST /api/v1/omnichannel/contacts/{identifier}/events`

For a host app that keeps the assignee and its own contact fields itself. Send one event after a change is saved, only when the value really changed.

```json
{ "eventId": "0f9b7c1e-...", "type": "conversation.assigned", "occurredAt": "2026-12-28T03:15:09Z",
  "source": "user", "actor": { "staffId": "user_x", "name": "Mei Tan" },
  "assignee": { "staffId": "user_a", "name": "Daniel Lim" }, "previousAssignee": null }
```

```json
{ "eventId": "7c2a...", "type": "contact.field_changed", "occurredAt": "2026-12-28T03:16:00Z",
  "source": "automation", "causedBy": { "runId": "run_1" },
  "fields": [ { "key": "ecohub:contact.city", "from": "KL", "to": "Penang" } ] }
```

* `source`: `user`, `automation` or `system`. A change an automation asked you for is `automation` with `causedBy.runId`, the `runId` of that host call: without it the same automation can start itself. A `runId` that is not one of your runs starts nothing.
* `assignee: null` means unassigned. `fields`: 1 to 50; `from` and `to` are text or `null`.
* `202 {"accepted":true,"duplicate":false}`. A repeated `eventId` answers `duplicate: true`. `404` for a contact outside your workspace, `422` for an incomplete body. Do not retry a `4xx`; retry `5xx`, `429` and timeouts.
* Conversation assigned gives `trigger.assigneeStaffId`, `.assigneeStaffName`, `.previousAssigneeStaffId`, `.previousAssigneeStaffName`, and is filtered by your staff. Contact field updated gives `trigger.fieldKey`, `.fromValue`, `.toValue`.

### Stop when, and automations running in a chat

An automation can be set to stop its waiting runs when a colleague replies, when a colleague assigns the chat, or when the chat is closed. Tell us who acted:

* `POST /messages`: a send with `sender` is a colleague's reply. Send `sender.automated: true` on every AI or automatic send. A send without `sender` is never a reply.
* `POST /contacts/{identifier}/conversation/open` and `/close` take an optional body `{"actor":{"type":"user|automation|customer","staffId":"...","name":"..."}}`.
* Assignment comes from your `conversation.assigned` events with `source: "user"`.

`GET /contacts/{identifier}/runs` lists the chat's unfinished runs: `{"data":[{"runId","workflowId","workflowName","status","startedAt","waitingOn"}]}` (`waitingOn` = `wait`, `question` or `null`). `POST /contacts/{identifier}/runs/{runId}/stop` with `{"staffId","staffName"}` answers `{"runId","status":"cancelled"}`; a finished run answers with its own status; a run of another chat or workspace is `404`.

Subscribe an endpoint to `automation.run` to follow without polling. `data.run` = `{id, workflowId, workflowName, contactId, state, waitingOn, status, reason}`; `state` is `waiting` when a run first pauses and `ended` when a paused run finishes or is stopped. The envelope `id` is `<runId>:<state>`.

### Shortcuts from a chat

`GET /workflows/shortcuts` lists the published, switched-on shortcuts, by name: `{"data":[{"workflowId","name","icon","description","fields":[{"key","label","type","required","options"}]}]}`. `type` is `text`, `number`, `date`, `boolean` or `list`; `icon` is a lucide name or `""`.

Run one with `POST /workflows/{workflowId}/runs`: `{"contact":"id:...","inputs":{"field1":"1200"},"startedBy":{"staffId","name"},"requestId":"..."}`. Values are text (`"2026-12-31"`, `"true"`). A required value left empty or a value of the wrong kind is `422` with `details.field` = its key, and nothing runs. A repeated `requestId` for the same workflow answers the first run. With `X-Fx-Api-Version: 4` a run also has `startedByName`.

### Incoming webhook: another system starts an automation

An automation whose trigger is `omnichannel.incoming_webhook` has one address. The trigger names how the customer is matched (`contactBy`: `phone`, `email` or `contactId`), where that value is in the posted JSON (`contactPath`, a dot path such as `order.customer.phone` or `items.0.id`) and up to 20 named values for later steps (`inputs`: `{key, label, path}`, read as `{{ trigger.input.<key> }}`).

With your key:

* `GET /workflows/{id}/incoming-webhook` answers `{"url","secretSet","lastRequest":{"receivedAt","outcome","body","runId"}}`. Before a secret is made, `url` and `lastRequest` are `null`. The secret is never returned here. An address that was switched off when a key was revoked keeps its `url` and answers `secretSet: false`.
* `POST /workflows/{id}/incoming-webhook/secret` makes the address and secret, or replaces the secret: `{"url","secret":"whsec_..."}`. This is the only answer that carries the secret. The old one stops working at once; the address stays, and is switched on again if it was off. The address belongs to the key that last made its secret.

The other system sends, with no API key, `POST {url}` with a JSON object of at most 64 KB and:

| Header | Value |
|---|---|
| `X-Fx-Timestamp` | unix seconds, at most 5 minutes from now |
| `X-Fx-Signature` | `sha256=` + hex HMAC-SHA256, keyed with the secret, of the timestamp, a `.`, and the raw body |
| `X-Fx-Event-Id` | 1 to 128 characters; one id starts one run (see "Repeats" below) |

```bash
SECRET='whsec_...'
BODY='{"order":{"id":"1001","customer":{"phone":"+60123456789"}}}'
TS=$(date +%s)
SIG=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.*= *//')
curl -X POST "$URL" -H 'Content-Type: application/json' \
  -H "X-Fx-Timestamp: $TS" -H "X-Fx-Signature: sha256=$SIG" \
  -H "X-Fx-Event-Id: order-1001" --data-raw "$BODY"
```

| Answer | When |
|---|---|
| `202 {"accepted":true,"duplicate":false}` | a run started; `duplicate: true` for a repeat, which starts nothing |
| `404 not_found` | unknown address, automation off or unpublished, no secret, or a missing, wrong or old signature. The answers do not differ. |
| `422 contact_not_found` | no single customer of the workspace matches; no customer is made |
| `422 invalid_request` | the body is not a JSON object, or there is no event id |
| `413`, `429` | over 64 KB, or over 60 requests a minute for the address |

**Repeats.** Each event starts one run, so it is safe to send a request again when you did not get an answer. A request is a repeat, and answers `202 {"accepted":true,"duplicate":true}`, when either is true:

* its `X-Fx-Event-Id` already started a run of this automation, whatever the timestamp and body;
* the same signed request, that is the same timestamp and the same body, was already accepted, whatever the event id.

Two requests with a different body, or with a different timestamp, are two requests, also in the same second. Put something that identifies the event in the body, such as the order number: two events with the same body and the same timestamp count as one. A request that was refused is not remembered; correct the cause and send it again.

Send requests over HTTPS, and keep the secret and the request headers out of your logs.

### Add an internal comment (note) - `POST /api/v1/omnichannel/contacts/{identifier}/comments`

An internal note on the thread - **never sent to the customer** (visible to your agents / in history).

```json
{ "body": "Customer asked for a refund - escalating." }
```

Returns `201` with the created note.

Returns the created `MessageItem` with `senderType: "SYSTEM"`.

> **A note looks like an outbound message when you read history back.** In the default shape check **`senderType === "SYSTEM"`**; under `?format=rio` it arrives as `traffic: "outgoing"` with **`sender.source === "system"`** (respond.io has no third traffic value). Either way, check it before rendering anything as "sent to the customer", or your agents will see internal notes presented as delivered WhatsApp messages.

### Mark a contact read - `POST /api/v1/omnichannel/contacts/{identifier}/read`

Call this when one of your staff opens the conversation. It takes no body. It does two things: the contact's `unreadCount` goes to `0`, and a WhatsApp read receipt (blue ticks) is sent to the customer for their latest message on each channel they have written to. **Only this route sends a read receipt**: reading history, fetching the contact or replying never does. The call waits for the provider, so allow up to 30 seconds. A customer message that arrives later counts as unread again.

```json
{
  "contactId": "c_123",
  "receipts": [
    { "channelId": "ch_1", "messageId": "m_456", "status": "sent" }
  ]
}
```

A contact that exists answers `200` unless Meta rate limits a channel (see below), and `unreadCount` is `0` afterwards even when a receipt failed. `messageId` is the same `id` as on `MessageItem`. `receipts` has one item per channel the customer has written on, and is `[]` when there is nothing to acknowledge. An unknown contact answers `404 contact_not_found`, like the other contact routes.

| `status` | Meaning | What to do |
|----|----|----|
| `sent` | The read receipt went out for that message. | Nothing. |
| `already_sent` | That message was already acknowledged by an earlier call. No new call was made. | Nothing. |
| `failed` | The receipt could not be sent. | Safe to call again, and the next call tries that channel again. It can repeat on every call, for example on a message older than 30 days, so do not alert or loop on it. |
| `channel_unavailable` | The channel is paused or disconnected, or has no usable number. | Nothing, unless you still use that channel: after it resumes, the next call answers for it again. This item stays until then. |
| `not_supported` | The channel type does not support read receipts (Messenger, Instagram, web chat). | Nothing. |

Each channel is handled on its own, so one `failed` never blocks another channel. This route creates no message and fires no webhook.

When Meta rate limits a channel's read receipt, the route answers `429 meta_rate_limited` with a `Retry-After` header (§10) after it has still tried the other channels. The body is the error envelope, with no `receipts`. By then `unreadCount` is already `0`, and every other channel was tried: a receipt that went out answers `already_sent` on a repeat call, and the others answer as in the table. When several channels are throttled, `Retry-After` is the longest of their waits (30 seconds for a channel where Meta gave none). Call again after the wait to retry the throttled channel.

### Erase a contact

`DELETE /api/v1/omnichannel/contacts/{identifier}` erases one contact of your key's own workspace for good. `{identifier}` is `id:<contactId>`, `phone:<number>` or a bare contact id, as on the other contact routes. Any API key of the workspace may call it. It cannot be undone. The log of the erase call shows `phone:<erased>` in place of the number.

```jsonc
// 200
{ "contactId": "…", "erasedAt": "2026-11-04T09:30:00Z", "messages": 14, "files": 4 }
```

`messages` counts the contact's messages (internal notes included) and `files` the stored files that were removed. A contact that does not exist in your workspace, a contact of another workspace, and a second call for a contact already erased all answer `404 contact_not_found`.

What goes: the contact, its messages and internal notes, their reactions, the conversation history entries, channel identities, tags on the contact, parked workflow steps (their runs end cancelled), the contact's place in broadcast audiences and recipient lists, and the stored files. The ids in earlier webhook deliveries to your endpoints are kept, but their payloads are reduced to ids only. An idea that named the contact as its submitter stays and loses that link.

Subscribe an endpoint to `contact.erased` (opt-in, like every event) to be told. One event per erase, sent once to each subscribed active endpoint that covers the workspace (endpoints for all channels) or one of the channels the contact had written on, with exactly two data fields: `contactId` and `erasedAt` (the same `erasedAt` as the response). The event holds no name, phone number or message.

A message from the same phone number after the erase, or a `POST /messages` to `phone:<number>`, creates a new contact with a new id and no link to the erased one. If the contact came from a respond.io import or sync, the erase leaves a marker for its respond.io id: a later one-off import or sync pass that meets that id writes nothing for it, and other respond.io contacts import as usual.

What an erase cannot reach: the chat on the customer's phone, media that Meta still holds on its side, copies your own systems keep (including copies you made from webhooks and reads), exports already downloaded, and core activity logs that mention the contact, which are purged after 30 days. Files uploaded before this feature for a voice note that was converted for sending may remain until storage is cleaned.


---

## 6b. `?format=rio` - the respond.io-shaped alternative

Every read endpoint in §6 and §6a accepts **`?format=rio`**, which returns respond.io-parity objects (`MessageObject` / `ContactObject`, §9.2) instead of the shapes above.

**Use it if** you are migrating an existing respond.io integration and want to keep your current wire types. **Ignore it otherwise** - the default is the richer shape and needs no query param.

| | default (`guide`) | `?format=rio` |
|----|----|----|
| History envelope | `{contactId, data, nextBefore}` | `{items, pagination:{next, previous}}` |
| Contact list envelope | `{data, total, page, pageSize}` | `{items, pagination}` |
| Message id | `id` | `messageId` |
| Time | `createdAt` (ISO-8601 Z) | `timestamp` (epoch seconds) |
| Direction | `senderType` (`AGENT`/`CONTACT`/`SYSTEM`) | `traffic` + `sender.source` |
| Body | `body` | `message.text` / `message.caption` |
| Contact status | `OPEN` (uppercase) | `open` (lowercase) |
| Paging | `?before=` only | two-way: `?before=` older, `?after=` newer |

Both shapes are built from the same internal objects, so they carry the same information and cannot drift apart. An unrecognised value is a **`422 invalid_request`**, never a silent fallback to the other shape - a typo must not hand you a payload you'll mis-parse.

Contact custom fields, tags and lifecycle (§9.1/§9.2) are shaped differently per family too: default `customFields` is an object (`{key: value}`), rio `custom_fields` is a `[{name, value}]` array; default `tags` is `[{id, name, emoji, color}]`, rio `tags` is bare name strings; default `lifecycle` is `{statusId, key, label, color, isWon, isLost}`, rio `lifecycle` is just the stage's label text (emoji included).

```bash
curl -s -H "Authorization: Bearer $FX_WORKSPACE_KEY" \
  "https://YOUR-FOUNDRYX-HOST/api/v1/omnichannel/contacts/phone:+60123456789/messages?format=rio"
```

When you follow a `pagination.next`/`previous` URL, `format=rio` is already carried in it - just follow it verbatim.

---

## 6c. Workflows

A workflow is a graph of trigger, action and `if` nodes that runs inside your workspace (reply to a message, tag a contact, call your own HTTPS endpoint, and so on). With your API key you can build, validate, publish, run and read the runs of workflows without the dashboard. Every route below is under `/api/v1/omnichannel`, takes the Bearer key, and answers camelCase JSON with ISO-8601 `Z` timestamps. Tenant and workspace come from the key; a `tenantId` or `workspaceId` in a body is ignored.

### Ownership

* A workflow you create through a key is **owned by the key's workspace**. Every key of that workspace sees and edits it, and your staff see it in the dashboard Workflows list like any other workflow.
* Workflows that staff built in the dashboard are **not visible to keys**.
* A key is identified by `apikey:<keyId>`, the same value a message sent with the key carries as its sender (`senderId`, section 7). It appears on the workflows, versions and runs the key creates, as shown below.
* Every miss answers the same `404 not_found` with the message "Workflow not found.": an unknown id, a workflow of another workspace or tenant, an archived workflow, and a staff-built workflow all look identical.
* Limits: **200 workflows per workspace** (create past it answers `422 invalid_request`), **200 nodes** per definition (`422 invalid_request`), and a request body of at most **256 KiB** (`422 invalid_request`).

### The workflow object

```json
{
  "id": "wf_example_1",
  "name": "Reply to hello",
  "description": "",
  "isActive": true,
  "publishedVersionId": null,
  "triggerType": "omnichannel.message_received",
  "draftDefinition": { "schemaVersion": 1, "nodes": [], "edges": [] },
  "createdBy": "apikey:key_example_1",
  "createdAt": "2026-11-04T08:00:00Z",
  "updatedAt": "2026-11-04T08:00:00Z"
}
```

`draftDefinition` is the definition you saved, with `schemaVersion` `1`. `publishedVersionId` is `null` until you publish. `createdBy` is `apikey:<keyId>` for a workflow made through a key.

### Node catalog - `GET /api/v1/omnichannel/workflows/catalog`

Lists the node types a key may use, with the pickers for your workspace only. `workspaceId` is your key's workspace: put it in the `workspaceId` field of each action that has one (triggers get it stamped on save).

```json
{
  "workspaceId": "<your workspace id>",
  "nodes": [
    {
      "type": "omnichannel.message_received",
      "kind": "trigger",
      "label": "Message received",
      "description": "…",
      "fields": [
        { "key": "channelId", "label": "Channel", "type": "omnichannelChannel", "required": false,
          "options": null, "showWhen": null, "mergeable": false }
      ],
      "outputs": [ { "key": "trigger.message.text", "label": "Message text", "type": "string" } ]
    },
    {
      "type": "if", "kind": "if", "label": "Condition",
      "description": "Branch the flow. Matching runs take the true path.",
      "fields": [], "outputs": [],
      "conditionFormat": {
        "configKey": "conditions", "type": "group", "combinator": ["and", "or"],
        "emptyAware": true,
        "rule": { "kind": "condition", "fact": "<merge path, e.g. trigger.message.text>", "operator": "<operator>", "value": "<value>" },
        "operators": ["eq", "neq", "contains", "does_not_contain", "in", "not_in", "gt", "gte", "lt", "lte", "between",
          "before", "after", "older_than", "newer_than", "is_true", "is_false", "contains_any", "contains_all",
          "not_contains", "exists", "not_exists"],
        "example": { "kind": "group", "combinator": "and", "emptyAware": true,
          "rules": [ { "kind": "condition", "fact": "trigger.message.text", "operator": "contains", "value": "hello" } ] },
        "ports": ["true", "false"]
      }
    }
  ],
  "options": {
    "channels": [ { "id": "ch_example_1", "name": "Support line", "channelType": "WHATSAPP" } ],
    "contactTags": [], "contactFields": [], "lifecycleStages": [], "closeReasons": [], "templates": [],
    "conditionFacts": [ { "key": "contact.tags", "label": "Tags", "type": "list", "options": [] } ],
    "automations": [ { "id": "wf_example_1", "name": "Send the price list" } ]
  }
}
```

* `kind` is `trigger`, `action` or `if`. A field's `showWhen` is `null` or `{ "field", "value" }`: show and use the field only when the named field holds that value. `mergeable: true` means the value may carry a `{{ … }}` merge token that is filled in at run time.
* Each output has a `type` (`string`, `number`, `boolean`, `date` or `list`), which says what a condition can ask about it.
* In a condition, `exists` and `does not exist` (`not_exists`) take no value. `older_than` and `newer_than` compare a date with a time ago: `value` is `{ "amount": 2, "unit": "minutes" | "hours" | "days" }`. With `emptyAware: true` on the root group (the builder writes it), `neq`, `not_in`, `not_contains` and `does_not_contain` are true when the value is empty; without it they are false, as every other operator is.
* The `if` entry has no fields. Its `conditionFormat` describes the `conditions` group it reads from the node's config; its `true` and `false` ports are the edge handles.
* `logic.branch` (**Branch**, `kind` `action`) has no fields. Its config is `{ "paths": [ { "id": "p1", "name": "VIP", "conditions": <group> } ] }`, 1 to 10 paths, each `conditions` in the same format as `if`. Paths are checked top to bottom and the first match wins. An edge leaves a path through `sourcePort` = the path's `id`, or `else` when none matched, so renaming or reordering a path keeps its edges. Publish refuses a path with no name or no rule. The step's output `path` is the name of the path taken.
* `omnichannel.date_range` (**Date range**) takes `workspaceId`, `startAt` and `endAt` (field type `dateTime`: `YYYY-MM-DDTHH:MM`, no zone). It follows the edge with `sourcePort` `inside` from the first to the last minute, both included, else `outside`, reading the times in the Business hours time zone. Publish refuses an end before the start; a run with no time zone set fails.
* `workflow.trigger` (**Trigger another automation**) takes `workflowId` (one of `options.automations`; field type `workflowRef`) and `values`, up to 20 `{ "key", "value" }` rows (`key`: a letter, then letters, digits or underscores; `value` may carry merge tokens, 1000 characters at most). It starts that workflow for the same contact and channel and continues at once, without waiting. The started workflow reads each value as `{{ trigger.input.<key> }}`. `contactId` and `payload` cannot be set with a key. A workflow of another workspace is refused at save, publish and run (`record_not_in_workspace`); one that is off, unpublished or archived fails the step with that reason. A chain stops after 5 hand-overs, and at 25 runs in all. The step's outputs are `runId`, `workflowId` and `workflowName`.
* `omnichannel.automation_started` (**Started by another automation**, a trigger) takes `inputs`, the values it expects (`{ "key", "label" }` rows), and runs only when `workflow.trigger` starts it. Its outputs include `trigger.parentRunId` and `trigger.parentWorkflowName`.
* `logic.jump` (**Jump to**, `kind` `action`) has no fields. Its config is `{ "targetNodeId": "act_1", "maxJumps": 3 }`: `maxJumps` 1 to 10, default 3; the target is an earlier step on the way to this one, never the trigger. It goes back to the target and runs from there again; once it has jumped `maxJumps` times it follows the edge with `sourcePort` `limit`. A run of an automation that holds a Jump to stops with an error at 500 steps. A run's trace then lists a step once per visit, in order, and a step that calls your app sends `X-Fx-Idempotency-Key` `{runId}:{nodeId}:{visit}` from the second visit (`{runId}:{nodeId}` on the first).
* The `entityType` field of the `entity.shortcut` trigger has one option, `omnichannel_contact`. A member field (for example an assignee filter) lists the members of your workspace as `{value, label}` options.
* `options` lists the ids you may put in the fields above, for **your key's workspace only**: its active channels (`{id, name, channelType}`, `channelType` one of `WHATSAPP`, `FACEBOOK`, `INSTAGRAM`, `WEBCHAT`), contact tags, contact fields, lifecycle stages, close reasons and templates.
* `options.conditionFacts` lists the customer values a condition can read **when its step runs** (keys starting `contact.`): tags, lifecycle stage, open or closed, channel, the last message times, custom fields, and, when your host declares the action `read_contact`, assigned and assignee. Your own host fields are `contact.field.<your field key>`. A condition on the assignee or a host field calls `read_contact` once per step run; if your host does not answer, the run fails. `read_contact` and `update_field` are not listed in `hostActions`.
* `options.automations` lists the workflows of your workspace that `workflow.trigger` can start now: published, switched on and about a contact.

### A file for Send message - `POST /api/v1/omnichannel/workflows/files`

`multipart/form-data` with one part, `file`. The answer is `201`:

```json
{ "fileId": "wff_example", "name": "price-list.pdf", "mimeType": "application/pdf", "sizeBytes": 48211, "kind": "DOCUMENT" }
```

* `kind` (`IMAGE`, `VIDEO`, `AUDIO`, `DOCUMENT`) is decided from the file's bytes. At most 16 MB, less when the workspace's limit for that kind is lower. A type that cannot be sent, an empty file or one over the limit answers `422 invalid_request` with `details.field` `file`; a body over 17 MB answers `413 body_too_large`.
* Each call stores a new file. A file no automation version names is removed after 7 days.
* The file belongs to your workspace; another workspace's `fileId` is refused at save and at run.

**Send message with a file** (`omnichannel.send_message`): `mode` `file`, `file` (a `fileId`, or an `https://` link, which may come from a merge token and is fetched under the same address rules as `http.request`), optional `caption`. Any mode may name `channelId`; without it the message goes on the channel the customer is on. A named channel needs its own open window and never falls back to another channel.

**Failed path:** `omnichannel.send_message`, `omnichannel.ask_question` and `http.request` have an extra edge handle, `failed`. With an edge wired to it, a step that fails takes that edge and the run goes on; later steps read `{{ nodes.<id>.error }}`. With none wired, the run fails as before.

**Ask a question** (`omnichannel.ask_question`):

* `answerType`: `text`, `choice`, `number` (optional `minValue`, `maxValue`), `email`, `phone`, `date` (answered as `2027-01-31`; a customer may write it day first), `link`, `rating` (1 to 5) or `location` (a shared location, `lat,lng` or a map link).
* `timeoutUnit` also takes `seconds` (at least 30).
* Edge handles `answer`, `invalid`, `timeout`, `failed`. The last wrong answer takes `invalid` when an edge is wired to it, otherwise `timeout`.
* `saveFieldKey` and `saveTagId` (with `workspaceId`) save a valid answer to a contact field, or add a tag, before the next step runs. An answer the field refuses fails the step.

### Secret headers - `POST /api/v1/omnichannel/workflows/secrets`

`{ "value": "Bearer ...", "host": "api.example.com" }` answers `201 { "secretId": "sec_...", "host": "api.example.com" }`. `PUT /api/v1/omnichannel/workflows/secrets/{secretId}` with the same body replaces the value from the next run, no publish needed. No route returns a value.

* In an `http.request` node a header row `{ "key": "Authorization", "value": "", "secretId": "sec_..." }` sends the stored value.
* A secret belongs to your workspace and is sent only to the host it was saved for. Another workspace's `secretId`, or a URL on another host, is refused at save, publish and run.
* The value is plain printable text on one line, at most 8000 characters; `422 invalid_request` names `details.field` `value` or `host`; an unknown `secretId` answers `404 not_found`. Do not log these request bodies.
* `http.request` also takes method `HEAD`, and `bodyMode` `form` (rows in `formFields`) or `xml` (merged values are escaped).

### Create, list, get, edit, delete

| Method | Path | Body | Returns |
|----|----|----|----|
| `POST` | `/workflows` | `{ name, description?, draftDefinition }` | `201` workflow |
| `GET` | `/workflows?limit=&cursor=` | | `200 { data[], nextCursor }` |
| `GET` | `/workflows/{id}` | | `200` workflow |
| `PATCH` | `/workflows/{id}` | `{ name?, description?, draftDefinition?, expectedUpdatedAt? }` | `200` workflow |
| `DELETE` | `/workflows/{id}` | | `204`, empty body |

* `name` is 1 to 200 characters, `description` at most 2000. A save checks the definition and answers the **first** problem it finds (see "What a key may put in a workflow" and "Workspace pinning") and answers `422` before anything is written.
* **Paging.** The list is newest first. `limit` is 1 to 100 (default 50). `nextCursor` is opaque: pass it back as `cursor`; `null` means the last page. A bad `limit` or `cursor` answers `422 invalid_request`.
* **Edit conflict.** Send the `updatedAt` you read as `expectedUpdatedAt` on `PATCH`. If the workflow changed after that instant the answer is `409 edit_conflict` and nothing is written; fetch it again and re-apply. Without `expectedUpdatedAt` the edit always applies.
* `DELETE` archives the workflow: it stops running and leaves the list, every route then answers `404` for it, and your staff can restore it from the dashboard Archived view (it is then owned by the same workspace again).

### Validate - `POST /api/v1/omnichannel/workflows/validate`

Takes `{ "draftDefinition": { … } }` and saves nothing. It reports the problems a save and a publish would raise, in one pass. If the definition has a shape problem (wrong `schemaVersion`, or more than 200 nodes) the answer holds only that issue, and the per-node checks are not run until it is fixed.

```json
{
  "valid": false,
  "issues": [
    { "code": "node_not_allowed", "message": "Node \"n2\" has type \"code.run\", which an API key cannot use.", "nodeId": "n2", "field": null },
    { "code": "invalid_definition", "message": "Node \"n3\": channelId is not in this workspace.", "nodeId": "n3", "field": "channelId" }
  ]
}
```

`code` is `node_not_allowed`, `invalid_definition` or `invalid_request` (more than 200 nodes). `nodeId` and `field` are `null` when an issue is not about one node or field. A body that is not a workflow definition at all answers `422 invalid_request` instead.

### Publish, unpublish, active

| Method | Path | Body | Returns |
|----|----|----|----|
| `POST` | `/workflows/{id}/publish` | none | `200` workflow, `publishedVersionId` set |
| `POST` | `/workflows/{id}/unpublish` | none | `200` workflow, `publishedVersionId` `null` |
| `PUT` | `/workflows/{id}/active` | `{ "isActive": true }` | `200` workflow |

Publish makes the draft the live version and runs the same checks as validate; the first problem is returned as `422 node_not_allowed` or `422 invalid_definition` (create and edit also answer the first issue only). `isActive` must be a JSON boolean. A published and active workflow runs on its trigger; an unpublished or inactive one does not.

### Versions - `GET /api/v1/omnichannel/workflows/{id}/versions?limit=&cursor=`

Newest first, paged like the list. `{ "data": [ { "id", "versionNumber", "publishedAt", "publishedBy", "definition" } ], "nextCursor" }`. `publishedBy` is `apikey:<keyId>` for a publish made through a key.

### Runs

* `GET /api/v1/omnichannel/workflows/{id}/runs?limit=&cursor=` - newest first, paged like the list: `{ "data": [ run ], "nextCursor" }`.
* `GET /api/v1/omnichannel/workflows/runs?limit=&cursor=&workflow_id=&status=&from=&to=` - every run of every workflow your workspace owns (archived workflows included), newest first, paged the same way (`limit` 1 to 100, default 50). `workflow_id` narrows to one owned workflow (another workspace's id answers `404 not_found`). `status` is `pending`, `running`, `waiting`, `success`, `failed` or `cancelled`. `from` (inclusive) and `to` (exclusive) are ISO-8601 timestamps on the run's creation time; a value with no offset is read as UTC, and `from` must be earlier than `to`. A bad filter or cursor answers `422 invalid_request`.
* `GET /api/v1/omnichannel/workflows/runs/{runId}` - one run with its nodes. A run of a workflow your workspace does not own answers `404 not_found`.

```json
{
  "id": "run_example_1",
  "workflowId": "wf_example_1",
  "status": "failed",
  "triggeredBy": "event",
  "actorId": "apikey:key_example_1",
  "error": null,
  "startedAt": "2026-11-04T08:01:00Z",
  "finishedAt": "2026-11-04T08:01:02Z",
  "nodes": [
    { "nodeId": "n1", "nodeType": "entity.shortcut", "status": "success", "input": null, "output": {}, "error": null },
    { "nodeId": "n2", "nodeType": "http.request", "status": "failed", "input": { "config": { "url": "https://example.com/hook", "headers": [ { "key": "X-Token", "value": "***" } ] }, "resolved": { "url": "https://example.com/hook" } }, "output": null, "error": "…" },
    { "nodeId": "n3", "nodeType": "omnichannel.add_tag", "status": "skipped", "input": null, "output": null, "error": null }
  ]
}
```

A run item has `id`, `workflowId`, `status`, `triggeredBy`, `actorId` (`apikey:<keyId>` when started through a key, else `null`), `error`, `startedAt` and `finishedAt` (`null` until set). `status` is one of `pending`, `running`, `waiting`, `success`, `failed`, `cancelled`; a node `status` is `pending`, `running`, `success`, `failed` or `skipped`. A node's `input` is `{ "config", "resolved" }`: the node's saved config, and `resolved`, the merge-token fields as rendered for this run (absent when there are none). Fields that carry secrets are masked in `config`: the `value` of each `http.request` header row reads `"***"` and its `key` stays. Trigger nodes have `input` `null`.

A run that is refused before any node executes has status `failed`, no node results, and an `error` that starts with a code: `node_not_allowed: …` (a node type outside the list below) or `record_not_in_workspace: …` (the contact, or the event the run started from, is outside the workflow's workspace). A node that touches a record outside the workspace at run fails with an `error` starting `record_not_in_workspace`.

With `X-Fx-Api-Version: 4` every run (both lists and the detail) also has `contactId`, `contactName`, `channelId`, `channelName`, `startedByName` and `stopReason`, each a string or `null`: a run about no customer, or about an erased one, has `null` contact keys, and `channelId` is set only when the trigger came from a channel. A node in the detail also has `visit` (1, 2, ...), because a step can run more than once.

### Run retention - `GET` / `PUT /api/v1/omnichannel/workflows/settings`

`GET` answers `{ "runRetentionDays": 30, "isDefault": true }`. `PUT` with `{ "runRetentionDays": 14 }` keeps the runs of the workflows your workspace owns for that many days (a whole number from 1 to 3650; anything else is `422 invalid_request`) and answers `{ "runRetentionDays": 14, "isDefault": false }`. The value is your workspace's own: it never changes another workspace's runs, even in the same account. Runs older than the value are deleted by a nightly job, and a lower value deletes older runs at the next run of that job. A run that is waiting is never deleted. Until you set a value, `isDefault` is `true` and the account's window (30 days unless changed) applies.

### Run a workflow for one contact - `POST /api/v1/omnichannel/workflows/{id}/runs`

Starts the **published** version of an owned, active workflow whose trigger is the contact shortcut (`entity.shortcut` on contacts), for one contact of your workspace.

```json
{ "contact": "phone:+60123456789", "inputs": { "orderRef": "ORD0001", "webhookUrl": "https://example.com/hook" } }
```

* `contact` is 1 to 200 characters and follows the `{identifier}` convention of section 6a (`phone:<e164>`, `id:<uuid>` or a bare id). It is **find-only**: a contact that is not in your workspace answers `404 contact_not_found` and no contact is created.
* `inputs` is optional: an object of at most **20 keys**, each key matching `^[A-Za-z][A-Za-z0-9_]{0,39}$`, each value a **string of at most 1000 characters**. Each pair is available to the workflow as `trigger.input.<key>` (for the example, `trigger.input.orderRef`). Anything else answers `422 invalid_request` and no run is created.
* Answers `202` with the run item (above, without `nodes`). The run proceeds after the answer; read it with the run routes.
* Checks run in this order, and the first failure is the answer: the workflow is yours (`404 not_found`), `inputs` (`422 invalid_request`), the contact (`404 contact_not_found`), then whether the workflow can run now: `409 workflow_not_runnable` with `details.reason` set to `unpublished`, `inactive` or `trigger` (the trigger is not the contact shortcut). A workflow whose run key renders empty for this contact and these `inputs` answers `422 invalid_request` with the message "This workflow needs a value for its run key. Send the input the key is built from." (it does not name the input); send the input the workflow's key uses and retry.

### What a key may put in a workflow

Only these node types. Anything else is refused with `422 node_not_allowed`, naming the node id and `nodeType`, on create, edit, validate and publish. The check also runs when a run starts, whoever published the version, so a run with a node outside this list fails before any node executes.

* **Triggers:** `omnichannel.message_received`, `omnichannel.conversation_opened`, `omnichannel.conversation_closed`, `omnichannel.conversation_assigned`, `omnichannel.contact_tag_added`, `omnichannel.contact_tag_removed`, `omnichannel.contact_field_changed`, `omnichannel.lifecycle_changed`, `omnichannel.broadcast_completed`, `omnichannel.automation_started`, `omnichannel.incoming_webhook`, and `entity.shortcut` with `entityType` `omnichannel_contact` only.
* **Actions:** `omnichannel.get_contact`, `omnichannel.send_message`, `omnichannel.add_tag`, `omnichannel.remove_tag`, `omnichannel.update_tags`, `omnichannel.update_field`, `omnichannel.update_lifecycle`, `omnichannel.open_conversation`, `omnichannel.close_conversation`, `omnichannel.add_comment`, `omnichannel.ask_question`, `omnichannel.wait`, `omnichannel.business_hours`, `omnichannel.date_range`, `omnichannel.host_call`, `omnichannel.assign_to`, `workflow.trigger`, `http.request`.
* **Branch:** `if`, `logic.branch`, `logic.jump`.

Trigger filters and values:

* `omnichannel.conversation_opened` and `omnichannel.conversation_closed` take `source`: `any` (the default), `customer`, `user` (a colleague) or `automation`. An inbound message is the customer; a running automation is `automation`; your open and close calls are what `actor.type` says, and with no `actor` they match only `any`.
* `omnichannel.lifecycle_changed` takes `fromStageId` and `toStageId` as one stage id or a list of them. `toStageId` may include `__no_stage__`, the stage being removed.
* `omnichannel.conversation_closed` gives `trigger.source`, `.openedAt`, `.closedAt`, `.timeToCloseSeconds`, `.firstResponseSeconds` (from the customer's latest message to the first reply, as in reports), `.incomingMessages`, `.outgoingMessages`, `.assigneeId` and `.assigneeName`. They cover the chat since the close before this one; the assignee is your latest `conversation.assigned` event where you send them.
* `omnichannel.update_tags` takes `addTagIds` and `removeTagIds` (tag ids, at least one, never the same id in both) and starts the tag automations once. `omnichannel.update_lifecycle` with `toStageId: "__no_stage__"` removes the stage. A `list` contact field in the catalog carries its `options`.

A node's `position` (`{ "x": 0, "y": 0 }`, finite numbers) is optional. On create, edit and validate, a node with no valid position is given one: `x` `0`, one row of 120 per node in definition order, starting 120 below the largest `y` you gave (or at `y` `0` when none), so the dashboard editor can draw it. Positions you gave that are valid are kept. The stored draft and every published version carry the positions.

A definition must have `schemaVersion` `1` (`422 invalid_definition` with `details.field` `schemaVersion` otherwise). A body that does not parse as a workflow definition at all answers `422 invalid_request` ("draftDefinition is not a valid workflow definition."). `invalid_definition` is used for the schemaVersion, workspace pinning and header problems, and for problems the publish check names.

### Workspace pinning

A workflow stays inside its owner workspace.

* **At save, publish and validate:** every literal id in a node's config (channel, tag, contact field, lifecycle stage, close reason, template, contact, member, workflow) must belong to your workspace, else `422 invalid_definition` with `details.nodeId` and `details.field`. The workspace of a trigger is set by the server to your workspace.
* **At run:** an id that arrives through a merge token or a record is checked when the node runs. A record outside the workspace fails that node with an error starting `record_not_in_workspace`, and nothing is sent or written. A run whose trigger contact, or whose trigger event, belongs to another workspace is refused before any node executes with the run `error` `record_not_in_workspace: …`; this includes a test run started by staff with another workspace's event.
* **Events:** an owned workflow fires only on events of its own workspace.

### Outbound URLs - `http.request`

The `http.request` node calls a URL you control. The rule is the one the consumer webhooks use:

* `https://` only. The address is checked before the call and again when the connection is made.
* Redirects are not followed.
* Request headers that change the framing or route of the request are refused: `Host`, `Connection`, `Content-Length`, `Transfer-Encoding`, `TE`, `Upgrade`, `Keep-Alive`, `Trailer`, `Expect`, `Forwarded`, `X-Forwarded-Host`, `X-Original-URL`, `X-Rewrite-URL` and any `Proxy-*`. A definition that sets one is refused at save, validate and publish with `422 invalid_definition` (`details.field` `headers`), and the node refuses it at run.
* The request asks for no content encoding. At most one `gzip` or `deflate` layer of a response is decoded, within the cap; any other encoding fails the node.
* The node has a deadline, `timeoutSeconds` (default 10 seconds, at most 30), that covers the whole exchange: resolving the name, connecting (at most 4 resolved addresses are tried) and the response headers and body.
* A response is read up to 256 KB; the cap counts the bytes received.
* A target is refused when it is, or a public-looking name resolves to, an address in any of these ranges: IPv4 `0.0.0.0/8`, `10.0.0.0/8`, `100.64.0.0/10`, `127.0.0.0/8`, `169.254.0.0/16`, `172.16.0.0/12`, `192.0.0.0/24`, `192.0.2.0/24`, `192.88.99.0/24`, `192.168.0.0/16`, `198.18.0.0/15`, `198.51.100.0/24`, `203.0.113.0/24`, `224.0.0.0/4`, `240.0.0.0/4`, `255.255.255.255`; IPv6 `::`, `::1`, `::ffff:0:0/96` (judged by the mapped IPv4 address), `64:ff9b::/96`, `64:ff9b:1::/48`, `100::/64`, `2001::/23`, `2001:db8::/32`, `2002::/16`, `fc00::/7`, `fe80::/10`, `fec0::/10`, `ff00::/8`. `localhost` and `.local` names are refused too. This is one rule for every outbound call the service makes for you (workflow requests, webhooks and media URLs).
* A refused target fails the node with the guard's message, the nodes after it are `skipped`, and no connection is attempted. The URL is checked when the node runs, so a URL taken from `inputs` is checked then.

### Calling your app - `omnichannel.host_call`

The `omnichannel.host_call` node calls your own app, signed, and hands the result to later steps. Connect your app once per workspace, with the workspace key.

* `PUT /api/v1/omnichannel/host-connection` body `{ "url", "secret", "actions" }`. `url` is an `https://` address (same address rule as `http.request`). `secret` is 32 to 200 characters you choose; it is stored encrypted and never returned. It is required on the first PUT and when `url` changes; see "Changing the address" below. On a later PUT with the same `url` you may leave it out to keep the stored one. `actions` lists what your app declares: `{ "key", "label", "inputs": [{ "key", "label", "type", "required" }], "outputs": [{ "key", "label", "type" }] }`, with `type` one of `text`, `number`, `boolean`, up to 50 actions and 20 fields each.
* `GET /api/v1/omnichannel/host-connection` returns `{ workspaceId, url, actions, updatedAt }` (404 until connected). `DELETE` removes it (204).
* `GET /workflows/catalog` lists the declared actions under `options.hostActions`.

**Changing the address.** A PUT whose `url` differs from the stored one must carry `secret`: the current one or a new one, which then replaces it. Without it the answer is `422 invalid_request` and nothing is saved. A PUT with the same `url` needs no `secret`, also when `actions` change. The letter case of `https` and of the host does not matter, no port is the same as `:443`, and `https://host` is the same as `https://host/`. Every other difference is a change: another host or port, and any difference in the path (its letter case and a final slash included), query, fragment or user info.

A node config is `{ "action": "<key>", "inputs": [{ "key", "value" }] }`; each value may hold merge tokens. At save, validate and publish the action must be declared and every required input given, else `422 invalid_definition` (`details.field` `action` or `inputs`). At run the inputs are typed as declared; an empty required input fails the node.

Each run step sends one `POST` to `url` with a JSON body `{ "action", "workspaceId", "workflowId", "runId", "nodeId", "input" }` and these headers:

* `X-Fx-Timestamp`: Unix seconds. Refuse a request whose timestamp is more than five minutes old.
* `X-Fx-Content-Sha256`: hex SHA-256 of the raw body.
* `X-Fx-Signature`: `sha256=` and the hex HMAC-SHA256 of `{timestamp}.{raw body}` with your secret (the same signature as consumer webhooks).
* `X-Fx-Idempotency-Key`: `{runId}:{nodeId}`. A retry of the same step repeats it.

Answer `2xx` with `{ "result": { "<output key>": value } }` holding every declared output with its declared type. Any other status, a missing output or a wrong type fails the node. Later steps read an output as `nodes.<nodeId>.result.<key>`. A test or sandbox run does not call your app; the node succeeds with `skipped` true and no result.

### Assigning a chat - `omnichannel.assign_to`

The step asks your app to assign the chat. Your app owns the staff, the turn order and who may be assigned. To support it, declare an action `assign_staff` with an input `mode` (`{ "key": "mode", "label": "Mode", "type": "text", "required": false }`) and register again. Only then does the catalog list the step and publish accept it; otherwise save, validate and publish answer `422 invalid_definition` (`details.field` `mode`), and a run of an already published step fails.

A node config is `{ "contactId", "mode", "staffId" | "staffIds" }`. Each run step sends the signed `POST` described above with `action` `assign_staff` and this `input`:

| `mode` | Also sent | Your app |
| --- | --- | --- |
| `user` | `staff`: one of your staff ids | Assigns that person |
| `round_robin` | `staffIds`: 1 to 50 ids | Assigns the next person in turn among those still eligible |
| `least_open` | `staffIds`: 1 to 50 ids | Assigns the eligible person with the fewest open chats |
| `lead_owner` | nothing | Assigns the owner of the lead linked to the chat |
| `unassign` | nothing | Clears the assignee |

`input` also holds `contactId`, and `channelId` when there is one; see "The channel of a call" below. The declared inputs of `assign_staff` are not checked for this step, so `staff` may stay required for your Call Host App steps.

Answer `200` with:

```json
{ "result": { "staffId": "user_b", "staffName": "Aisyah Rahman", "assigned": true, "changed": true,
              "skipped": [ { "staffId": "user_a", "staffName": "Daniel Lim" } ] } }
```

`staffId` must be a string. When nobody can be assigned answer `200` with `"staffId": ""` and `"assigned": false`, and leave the chat as it was. `skipped` is optional. A non-2xx answer (put your code in `detail`), no answer within 15 seconds or an answer with no `result.staffId` fails the step; it is not retried. A repeat of one `X-Fx-Idempotency-Key` must answer what the first call answered and must not move the turn order again. Keep one turn order per `(workflowId, nodeId)`.

Later steps read `nodes.<nodeId>.staffId`, `.staffName`, `.assigned`, `.changed` and `.skippedStaff` (names, comma separated). These come straight from `result`; your declared outputs do not filter them. A test or sandbox run does not call your app.

In the builder package the step picks people from the staff list your frontend passes as `adapter.staff` (package 0.5.0 or later); without it the step is not offered.

#### Giving the chat to an AI agent

The step gets one more way, "An AI agent" (`mode` `ai_agent`), when your app also declares the action `assign_ai_agent` with the input `alsoFromPerson` (`boolean`). `assign_staff` with `mode` stays needed for the step itself. Without the input the catalog does not list the way, save, validate and publish answer `422 invalid_definition` (`details.field` `mode`), and a run of an already published step fails.

Declare `alsoFromPerson`, and `triggerMessageId` below if you want it, with `"required": false`. A required input would also be asked of your Call Host App steps that name `assign_ai_agent` without it: they can no longer be saved or published, and a run of a published one fails.

A node config is `{ "contactId", "mode": "ai_agent", "agentId", "alsoFromPerson" }`. `alsoFromPerson` is a JSON boolean; anything else, also the text `"true"`, is sent as `false`. The signed `POST` has `action` `assign_ai_agent` and this `input`:

```json
{ "contactId": "<contact id>", "channelId": "<channel id>", "agentId": "agent_1", "alsoFromPerson": false,
  "triggerMessageId": "<message id>" }
```

* `alsoFromPerson` is always there, `true` or `false`: may the agent take a chat that a person has.
* `channelId` is there when there is one; see "The channel of a call" below.
* `triggerMessageId` is sent only when you declare that input (`text`). It is the id of the message that started the run, the same as `data.message.id` of your `message.inbound` webhook. It is absent when no message started the run (a tag, a field, a stage, an opened conversation), when another automation started it, or when the step names another contact than the one who wrote it. After an Ask a question step it is still the message that started the run, not the answer. The call can arrive before the webhook.

Answer `200`, also when the agent does not get the chat:

```json
{ "result": { "assigned": false, "reason": "person_has_chat", "why": "A person has this chat.",
              "agentId": "agent_1", "agentName": "Sales helper" } }
```

`assigned` must be a boolean. A "no" does not fail the run. A non-2xx answer, no answer within 15 seconds or an answer with no `result.assigned` fails the step; it is not retried. A repeat of one `X-Fx-Idempotency-Key` must answer what the first call answered.

Later steps read `.assigned`, `.agentName` and `.whyNot`: your `why`, else your `reason`, else "The host gave no reason.", and empty when the agent got the chat. `.agentName` and `.whyNot` are cut at 500 characters. `.changed` is the same as `.assigned`; `.staffId`, `.staffName` and `.skippedStaff` are empty, because an agent is not one of your staff.

In the builder package (0.7.0 or later) the agents come from `adapter.aiAgents`; without it the way is not offered. Omit it when you have no agents: an empty list still offers the way. An optional `aiAgents.help` is one line in your own words, shown under the list of agents.

Order of deployment: first your frontend with that package version and `adapter.aiAgents`, and your handler for the call; last, register the action with `alsoFromPerson` and `triggerMessageId`, both with `"required": false`. An older builder shows the agent as a text field.

### The channel of a call

The signed calls `assign_staff`, `assign_ai_agent` (from the Assign to step), `update_field` and `read_contact` name the conversation they mean with `channelId`:

* When the trigger names a channel (message received, conversation opened), it is that channel for the whole run, also after the run itself writes on another one.
* When it names none (for example a tag, a field or a lifecycle stage), it is the channel of the contact's latest message when the run started, incoming or sent by your side.
* When such a run itself writes to the contact, later calls name the channel it wrote on: that of the latest message it sent, or of the reply that ended its Ask a question step, whichever is last. A message that was refused or failed does not count, nor does one to another contact. A failure that is reported after the step counts from the next waiting step or question on.
* Any other message that arrives during the run does not change the channel, and every repeat of a call names the same one.
* The key is absent when the contact had no message by then, or when the channel is not in the workflow's workspace.

A shortcut and a closed conversation do not say their own channel yet, so their runs follow the rule for a trigger that names none. That can be another channel than the one the shortcut was used on or the conversation was closed on.

An `omnichannel.host_call` action gets the same value when it declares an optional `text` input `channelId` and the workflow's author left that input empty. It is the channel of the contact in the action's `contactId` input, when it has one, else of the contact the run is about. A value the author wrote is never replaced. An action that does not declare the input gets nothing.

You may get a `channelId` whose conversation you have not received yet. Do not use another conversation of the contact in its place.

### Updating one of your own fields - `update_field`

The Update contact field step, and an Ask a question step that saves its answer, can name a field your app owns (`ecohub:...`). Declare an action `update_field` (`{ "key": "update_field", "label": "Update a field", "inputs": [], "outputs": [] }`) and register again: from the next run on, workflows already published included, a workflow made with a workspace key sends the signed `POST` described above with `action` `update_field` and this `input`:

```json
{ "contactId": "<contact id>", "channelId": "<channel id>", "fieldKey": "ecohub:lead.budget", "value": "12000", "clear": false }
```

`channelId` is there when there is one; see "The channel of a call" above. `value` is always text, and `null` when `clear` is true. The declared inputs and outputs are not checked for this step, and the action is not listed in `options.hostActions`.

Answer `200` with `{ "result": {} }` once the field is written. A non-2xx answer, `"ok": false`, no answer within 15 seconds or an answer with no `result` object fails the step; the run shows your `message`, else your `detail`. It is not retried, and the `host.action` event is not sent instead.

Without the declared action, the step of a workflow that follows the workspace's own registration sends the `host.action` event (section 7), and so does a workflow made in the dashboard. A workflow made with a key that has a registration of its own never sends it, because the webhook may be another server: the step fails with the reason.

### A test server's own address - `/host-connection/this-key`

`PUT /api/v1/omnichannel/host-connection/this-key` takes the same body and gives the same answer and errors as `PUT /host-connection` (a changed `url` needs `secret` here too), but registers the address for the calling key only. `GET` (`404 not_found` when none) and `DELETE` (`204`) exist too. Give a test server its own workspace key and register it here; do not use it in production, whose key rotation would stop its automations.

Host calls (`omnichannel.assign_to`, `omnichannel.host_call` and `update_field`) of a workflow are decided by **the key that created the workflow**, read when the step runs:

| The creating key | Where the call goes |
| --- | --- |
| Never registered on `this-key` | The workspace's address |
| Registered, and the key is live | The address it registered |
| Registered, then revoked | Nowhere: the step fails |
| Registered, then `DELETE`d | Nowhere: the step fails |

There is never a switch to the workspace's address. Save, validate and publish of such a workflow are refused (`422 invalid_definition`) with the same reason, and the catalog of a key whose registration was deleted lists no host actions. A new `PUT` with that key (with a `secret`) brings it back. A new key does not take over workflows made with an old one.

Updating one of your own fields follows the same rule when the step runs. The difference: save, validate and publish do not check it.

Register right after the test server gets its key: until a key has registered once it behaves like any other key. This covers host calls only; a test workflow still runs on the workspace's real chats, sends real messages and raises the same webhooks.

---

## 6d. Business hours

The business hours that the `omnichannel.business_hours` node reads and the dashboard Business hours tab shows. A key reads and writes its **own workspace** only.

### `GET /api/v1/omnichannel/business-hours`

```json
{
  "workspaceId": "ws_example_1",
  "timezone": "Asia/Kuala_Lumpur",
  "windows": {
    "mon": [ { "from": "09:00", "to": "18:00" } ], "tue": [ { "from": "09:00", "to": "18:00" } ],
    "wed": [], "thu": [], "fri": [], "sat": [], "sun": []
  },
  "source": "workspace"
}
```

`source` says where the hours come from: `workspace` (this workspace has its own), `tenant` (the account-wide default applies, and `timezone` and `windows` are that default's), or `none` (neither is set: `timezone` is `null` and every day in `windows` is `[]`). Another workspace's hours are never returned.

### `PUT /api/v1/omnichannel/business-hours`

Body `{ "timezone": "Asia/Kuala_Lumpur", "windows": { "mon": [ { "from": "09:00", "to": "18:00" } ], … } }`, the same body as the dashboard. `timezone` is an IANA name; `windows` has the keys `mon` to `sun`, each a list of `{from, to}` in `HH:MM` (a window whose `to` is not after `from` runs overnight). Answers `200` in the shape above with `source` `workspace`. This sets your workspace's own hours; it never changes the account-wide default or another workspace, and the dashboard and the business hours node read the new value straight away.

An invalid body answers `422 invalid_request` with the problems keyed by field, and nothing is written:

```json
{ "error": { "code": "invalid_request", "message": "The business hours are not valid.", "details": { "fieldErrors": { "timezone": "Unknown timezone: 'Mars/Base' (use an IANA name)." } } } }
```

`fieldErrors` is keyed `timezone` and `windows`. Only the first `windows` problem is reported; its message names the day and window it is about (for example `mon.0: …`).

---

## 6e. Partner API (provisioning organisations)

**Who it is for:** a client application that serves many organisations of its own (for example a CRM where each customer company needs its own WhatsApp numbers) and wants to set them up without asking Foundryx staff for every one. Each of its organisations becomes one workspace under the client application's **client app** (below), in its own tenant or in a tenant it shares with other client applications.

**Client apps.** Inside a tenant, each consuming application is recorded as a **client app**, and every workspace and partner key belongs to one client app (client app → workspaces → channels). A tenant may hold several client apps; your partner key belongs to exactly one of them, and everything it reaches is limited to that client app. Workspaces you create through the partner route join your key's client app.

**Nothing changes for existing integrations.** Partner routes live under `/api/v1/omnichannel/partner/*` and accept only a partner key. Workspace keys (`fxw_live_`) and every route in sections 3 to 6d behave exactly as before.

### How a partner key is issued

A partner key (`fxp_live_...`) is minted from the Foundryx dashboard by an admin of your tenant who holds the **Partner API Keys: Manage** permission. It is never self-serve from the API. The full key is shown **once** at mint time; store it like a password. When the tenant holds several client apps, the admin picks the one the key acts for (otherwise the key belongs to the tenant's default client app); ask for the key of your own client app. The admin can list keys, revoke one, and set each key's **allowed return origins** (exact `https://host[:port]` origins, checked by the hosted connect sessions below; `http://` only for `localhost`).

```
Authorization: Bearer fxp_live_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

* The key **encodes your tenant** and nothing else. You never send a tenant id.
* Missing, malformed, unknown or revoked key, or a workspace key, answers `401 invalid_api_key`. A partner key on a workspace-key route also answers `401 invalid_api_key`.
* Tenant suspended or archived, or the omnichannel service off for the tenant: `403 service_not_enabled`.
* The key's client app disabled by Foundryx staff: `403 client_app_disabled` ("This client app is disabled.") on every partner route. Workspace keys of that tenant keep working, and webhooks keep being delivered.
* The per-key limits of section 3a apply to each partner key on its own (10 in progress, 600 per minute, `429 rate_limited` with `Retry-After`).
* Errors use the `/api/v1` envelope of section 3.

### `GET /api/v1/omnichannel/partner/me`

Proves the key works and shows what it is bound to.

```json
{ "tenantId": "8b1f...", "tenantName": "EcoHub", "keyId": "3c9e...", "keyName": "EcoHub production", "clientAppId": "a41d...", "clientAppName": "EcoHub" }
```

### Workspaces: one per organisation

Each of your organisations is one workspace, keyed by **your own organisation id** (`externalOrgId`): 1 to 128 characters, letters, digits, `.`, `_`, `:` and `-`, starting with a letter or digit. Anything else answers `422 invalid_request`.

**`PUT /api/v1/omnichannel/partner/workspaces/{externalOrgId}`** body `{ "name": "Acme Sdn Bhd" }` (1 to 200 characters) answers `200` with the workspace:

```json
{
  "id": "5f0c...",
  "externalOrgId": "org-42",
  "name": "Acme Sdn Bhd",
  "status": "ACTIVE",
  "createdAt": "2026-11-18T01:02:03Z",
  "channels": []
}
```

* **Idempotent.** The first call creates the workspace in your tenant, in your key's client app; every later call with the same `externalOrgId` returns the same workspace (same `id`), also when two first calls arrive at the same time. A different `name` renames it. Call it whenever you are unsure whether the organisation exists.
* `channels` is the list of section 5a (`PublicChannelItem`), empty until a number is connected.
* If Foundryx staff trash the workspace in the dashboard, it is no longer returned (`404`) and the next `PUT` creates a new workspace for that `externalOrgId`.

**`GET /api/v1/omnichannel/partner/workspaces?externalOrgId=&page=&pageSize=`** lists your client app's live workspaces, oldest first, as `{ "data": [workspace...], "total", "page", "pageSize" }` (`page` from 0, `pageSize` 1 to 100, default 25). Workspaces of another client app in the same tenant are not listed. A workspace of your client app that was not created through the partner route (for example the existing workspace your client app is named after) is listed too, with `externalOrgId: null`.

**`GET /api/v1/omnichannel/partner/workspaces/{workspaceId}`** returns one workspace. **`GET /api/v1/omnichannel/partner/workspaces/{workspaceId}/channels`** returns `{ "data": [PublicChannelItem...] }`, the same list as section 5a.

**`POST /api/v1/omnichannel/partner/workspaces/{workspaceId}/channels/{channelId}/disconnect`** (no body) disconnects one number of the workspace, exactly as a Foundryx admin's disconnect in the dashboard does: the channel stops sending and receiving, is no longer listed, and `channel.updated` fires (section 7) with the channel disconnected. Meta is not called, so the number stays registered on the Meta side and can be connected again later. Answers `200` with `{ "data": [PublicChannelItem...] }`, the workspace's remaining channels. A channel id that is unknown, already disconnected or belongs to another workspace answers `404 channel_not_found` ("Channel not found."); a workspace outside your client app answers `404 workspace_not_found`.

### One workspace key per organisation

Your partner key does not send messages. For each organisation, mint one ordinary workspace key (`fxw_live_...`) and use it on the existing API (sections 3 to 7) exactly as any other consumer does. It is the same kind of key a Foundryx admin mints in the dashboard: full power in its own workspace, same limits, same webhooks.

**`POST /api/v1/omnichannel/partner/workspaces/{workspaceId}/api-keys`** body `{ "name": "EcoHub org-42" }` (1 to 120 characters) answers `201`:

```json
{
  "key": { "id": "9d2a...", "workspaceId": "5f0c...", "name": "EcoHub org-42", "keyPrefix": "AbCdEfGh", "maskedKey": "fxw_live_AbCdEfGh••••", "status": "ACTIVE", "lastUsedAt": null, "revokedAt": null, "createdAt": "2026-11-18T01:02:03Z", "webhookEndpointCount": 0 },
  "fullKey": "fxw_live_..."
}
```

`fullKey` is shown **once**; store it encrypted. The key also appears in the dashboard's key list for that workspace.

**`GET /api/v1/omnichannel/partner/workspaces/{workspaceId}/api-keys`** lists the workspace's keys (`{ "data": [key...] }`, never the full key). **`POST /api/v1/omnichannel/partner/workspaces/{workspaceId}/api-keys/{keyId}/revoke`** revokes one and answers the key with `status: "REVOKED"`; repeating it changes nothing. As with a dashboard revoke, the webhook endpoints the key owns are paused (section 7); resume them with another live key. The body is optional: `{"switchOff": true}` also switches off the incoming webhooks and automations made with the key, and `{"switchOff": false}` keeps everything on, webhook endpoints included. `"switchOffUnknown": true` also switches off the workspace's webhooks that store no key. To switch an item on again with another live key: `PUT /workflows/{id}/active` for an automation, a new secret for an incoming webhook (section 6a). Runs already started continue. An unknown key id, or one of another workspace, answers `404 api_key_not_found`; a workspace outside your client app answers `404 workspace_not_found`.

### Connecting WhatsApp numbers (hosted connect sessions)

A connect session lets one of your organisations connect its own WhatsApp numbers through Meta's sign-up window, without a Foundryx admin. It finishes in **two steps**: the Meta sign-in only authorizes the session, and the channels are created when **your backend** calls `complete`, after it has checked that the user who came back is the one who started. A Facebook Page (Messenger and Instagram) connects through the same routes with `"channelType": "FACEBOOK"`; see "Connecting a Facebook Page" below for what differs.

**Off until configured.** Until the Foundryx deployment switches the feature on, every route of this section answers `503 connect_not_configured` ("Hosted connect is not configured.").

**`POST /api/v1/omnichannel/partner/workspaces/{workspaceId}/connect-sessions`**

```json
{ "channelType": "WHATSAPP", "returnUrl": "https://app.example.com/settings/messaging/whatsapp/return", "clientState": "your-nonce" }
```

* `channelType`: optional, `"WHATSAPP"` (the default) or `"FACEBOOK"` (a Facebook Page, below). Any other value answers `422 invalid_request`.
* `returnUrl`: required, at most 2048 characters, an absolute URL whose exact origin (`scheme://host[:port]`) is one of the partner key's **allowed return origins**. A path and a query are allowed; credentials, a fragment and spaces are not. A key with no allowed origins refuses every URL. Otherwise `422 invalid_return_url`.
* `clientState`: optional, at most 512 characters, opaque. It is given back to you on the return URL as `state`. Use it to tie the return to the user who started (for example a nonce you store hashed).

Answers `201`:

```json
{ "id": "c1a2...", "workspaceId": "5f0c...", "status": "OPEN", "url": "https://www.facebook.com/{version}/dialog/oauth?...", "expiresAt": "2026-11-20T10:30:00Z" }
```

Open `url` in a popup or the same tab. The link works once and expires at `expiresAt` (30 minutes by default). A workspace outside your client app answers `404 workspace_not_found`.

**The return.** After the Meta sign-in, the Foundryx sign-up page sends the browser to your `returnUrl` with three query parameters added (any earlier values of these three names are replaced; your other parameters are kept):

| Parameter | Value |
|---|---|
| `session` | the session `id` |
| `status` | `authorized` (signed in; call `complete`), `cancelled` (the user stopped at Meta, or you cancelled the session while the sign-in was finishing; no token is kept) or `failed` (the Meta sign-in could not be used) |
| `state` | your `clientState`, when you sent one |

Treat the return as a hint only: always read the session from your backend before acting.

**`GET /api/v1/omnichannel/partner/connect-sessions/{id}`** answers the session:

```json
{ "id": "c1a2...", "workspaceId": "5f0c...", "channelType": "WHATSAPP", "status": "AUTHORIZED", "channelIds": [], "errorCode": null, "createdAt": "2026-11-20T10:00:00Z", "expiresAt": "2026-11-20T10:30:00Z", "completedAt": null }
```

`status` is one of `OPEN` (waiting for the Meta sign-in), `AUTHORIZED` (signed in, ready to complete), `COMPLETED`, `FAILED`, `CANCELLED`, `EXPIRED`. Check that `workspaceId` is the workspace of the organisation the returning user belongs to before you complete.

**`POST /api/v1/omnichannel/partner/connect-sessions/{id}/complete`** (no body) creates the channels and answers the session plus `channels` (section 5a items of the channels it created that are still live):

* Every number of the Meta account that is not already connected anywhere on Foundryx becomes **its own channel** in the session's workspace. A number already connected (in any workspace) is skipped.
* `COMPLETED` with `channelIds` when at least one channel was created. Otherwise `FAILED` with `errorCode`: `phone_number_in_use` (every number is already connected; no other organisation is named), `no_number_found` (the Meta account has no WhatsApp number) or `code_exchange_failed`.
* Repeating `complete` on a `COMPLETED` session answers the same result and creates nothing.
* If `complete` answers an error part way, the session stays `AUTHORIZED`: call `complete` again. Channels the first call already created are kept and are part of the `COMPLETED` result; they are not reported as `phone_number_in_use`.
* A session that is not `AUTHORIZED` (still `OPEN`, or `CANCELLED`, `FAILED`, `EXPIRED`) answers `409 connect_session_not_authorized`. So does a `complete` sent while another `complete` of the same session is still running; read the session and retry if it is still `AUTHORIZED`.
* Each new channel fires `channel.updated` (section 7) for endpoints that subscribed to it, and appears in `GET /partner/workspaces/{workspaceId}/channels` and in the workspace key's `GET /channels`.

**`POST /api/v1/omnichannel/partner/connect-sessions/{id}/cancel`** (no body) ends an `OPEN` or `AUTHORIZED` session (`CANCELLED`) and answers the session. It is idempotent; on a session that already ended, or one whose `complete` is still running, it changes nothing and answers it as it is.

**Scope.** Any active partner key of the same client app may read, complete or cancel a session (so a key rotation does not strand one). A session id of another tenant or another client app, or an unknown id, answers the same `404 connect_session_not_found` ("Connect session not found."). A disabled client app answers `403 client_app_disabled`, as on every partner route. When a tenant admin moves the session's workspace to another client app, the session stops working (completion answers `404 connect_session_not_found`); start a new one with a key of the workspace's new client app.

**`POST /api/v1/omnichannel/connect/wa-callback`** is public and is called only by the Foundryx sign-up page (`/wa-callback`), never by your backend: body `{ "state", "code"?, "error"? }`, answer `200 { "redirect" }` (a Page session can answer `pagePicker` instead; see "Connecting a Facebook Page"). An unknown, already used or expired state, or a session whose client app is disabled or whose workspace was trashed or moved to another client app, answers `404 connect_session_not_found`; repeated misses from one address answer `429 rate_limited` with `Retry-After`.

### Connecting a Facebook Page (Messenger and Instagram)

The same routes as WhatsApp, with `"channelType": "FACEBOOK"` on create. One session connects **one Facebook Page**: a `FACEBOOK` (Messenger) channel for the Page, plus an `INSTAGRAM` channel when the Page has a linked Instagram professional account.

```json
{ "channelType": "FACEBOOK", "returnUrl": "https://app.example.com/settings/messaging/meta/return", "clientState": "your-nonce" }
```

* **Off until configured.** The Page connect has its own Meta configuration on the Foundryx side; until it is set, a `FACEBOOK` create answers `503 connect_not_configured` even when WhatsApp connect works.
* `url` is Meta's Facebook Login for Business dialog. The user signs in and grants access to their Pages (and the linked Instagram accounts).
* Back from Meta, the Foundryx page (`/wa-callback`) shows the Pages the user granted, each with its linked Instagram username, and only those that would connect something (a Page whose Messenger and Instagram are both already connected anywhere on Foundryx is not offered). The user picks one Page and confirms, or cancels. While the user is on that list the session reads `OPEN`.
* The browser is then sent to your `returnUrl` exactly as for WhatsApp: `status=authorized` (a Page was chosen; call `complete`), `cancelled` (the user stopped at Meta or on the Page list) or `failed`. A failure before the list sets `errorCode` `code_exchange_failed`, or `no_page_found` when the user granted no Page. A failure on the list sets `page_select_attempts_exceeded`: three Page ids that were not on the list were sent for the session (only a tampered request does that); start a new session.
* `GET /partner/connect-sessions/{id}` reads `"channelType": "FACEBOOK"`; the statuses are the same.

`complete` (only when `AUTHORIZED`, same retry and idempotency rules as WhatsApp):

* Creates, in the session's workspace, a `FACEBOOK` channel named after the Page and, when the Page has a linked Instagram professional account, an `INSTAGRAM` channel named after the Instagram username.
* Subscribes the Page to the Foundryx Meta app's messaging webhook fields (`messages`, `messaging_postbacks`, `message_reads`, `message_deliveries`, `message_reactions`, `messaging_referrals`), adding them to the Page's existing subscription. A subscription failure does not fail the connect.
* A Page or Instagram account can belong to one live channel on Foundryx. One already connected (in any workspace) is skipped and the other is still created.
* `COMPLETED` with `channelIds` when at least one channel was created. Otherwise `FAILED` with `errorCode`: `page_in_use` (the Page and its Instagram account are both already connected), `page_not_found` (the chosen Page can no longer be reached with the user's grant) or `code_exchange_failed`.
* Each new channel fires `channel.updated` and appears in `GET /partner/workspaces/{workspaceId}/channels` and the workspace key's `GET /channels` with `channelType` `FACEBOOK` or `INSTAGRAM`, `displayPhoneNumber: null` and `verifiedName: null`.

**Disconnect** is the route above, once per channel: Messenger and Instagram are two channels. Meta is not called; the Page can be connected again with a new session.

**Messages** use the workspace key and the existing API unchanged. An all-channels webhook endpoint (section 7) also receives the events of these channels. A Messenger or Instagram contact has no phone number (`phone: null`): identify it by the Foundryx contact id (`data.contact.id` on `message.inbound`), which is one per person per Page (or per Instagram account); the same person on Messenger, Instagram and WhatsApp is three contacts. Send with `{"to": "id:<contactId>", "channelId": "<the FACEBOOK or INSTAGRAM channel id>", ...}`. The 24-hour rule and `409 messaging_window_closed` of section 4.1 apply; there are no templates on these channels.

**`POST /api/v1/omnichannel/connect/page-select`** is public and is called only by the Foundryx page: when the `wa-callback` answer carries `pagePicker` (`{ "pickToken", "pages": [{ "id", "name", "igUsername"?, "connected" }] }`) instead of `redirect`, the page sends `{ "pickToken", "pageId"? }` (no `pageId` = cancel) and gets `200 { "redirect" }`. The pick token works once; an unknown, used or expired one answers `404 connect_session_not_found` with the same throttle; a `pageId` that was not offered answers `422 invalid_page` and counts toward the same throttle; the third one for the same pick token ends the session `FAILED` (`page_select_attempts_exceeded`), clears its token and answers `200 { "redirect" }` with `status=failed`, after which the pick token answers `404`.

### Isolation

Every partner route reads and writes only your own client app in your own tenant. A workspace id that belongs to another tenant or to another client app, does not exist, or is trashed answers the same `404 workspace_not_found` ("Workspace not found."), so nothing tells you whether it exists elsewhere. The same `externalOrgId` in another client app (of your tenant or any other) is a different organisation.

---

## 7. Receiving events (webhooks: Foundryx → you)

Foundryx POSTs a **signed JSON envelope** to each callback URL you registered for the channel, for each event type you subscribed to.

> Webhook payloads use the **§9.1** shapes (`MessageItem`, `ThreadItem`) - the same shapes the read endpoints return by default, so one internal type covers both surfaces. An inbound WhatsApp voice note arrives as `VOICE` (`voice` in the `?format=rio` shape) with the provider's own type, which starts with `audio/ogg`, and is not converted.

### Subscribable event types

| Event | Fires when |
|----|----|
| `message.inbound` | The user sends you a message (any type) |
| `message.outbound` | Foundryx sends a message on your channel (your API call, a workflow, an inbox agent or a broadcast). **Opt-in**: you receive nothing new unless you subscribe to it |
| `message.status` | A message you sent changes state (SENT/DELIVERED/READ/FAILED). `SENT` fires when Meta accepts the send and `FAILED` fires on a synchronous send failure, as well as on the later delivery receipts |
| `message.reaction` | A reaction is added/removed on a message |
| `message.note` | A workflow's **Add comment** step saved an internal note. **Opt-in**: you receive nothing unless you subscribe to it. Staff notes and notes added with `POST /contacts/{identifier}/comments` are not sent |
| `contact.erased` | A contact was erased with `DELETE /contacts/{identifier}`. **Opt-in** (§6a). `data` is `{ "contactId", "erasedAt" }` and nothing else |
| `contact.referral` | A contact tapped a Meta ad and opened an existing thread without sending a message (Messenger or Instagram `referral`). **Opt-in, version 3 and up**: an endpoint on version 1 or 2 never receives it. `data` is `{ "contact": { ThreadItem }, "referral": { … } }`, the referral shaped as in §9.1 |
| `host.action` | **Opt-in, a request rather than a notification.** Sent only for a workflow that follows the workspace's own registration, when that does not declare `update_field`, or that was made in the dashboard (section 6c). A workflow's "Update contact field" step with a host field key (`ecohub:...`) POSTs this event, signed as every other event, to the workspace's ACTIVE all-channels endpoint that lists it, and waits up to 15 seconds for the answer. `data` is `{ "action": "update_field", "contactId", "conversationId", "fieldKey", "value", "clear", "runId" }`: `value` is the merge-rendered text (`null` when `clear` is true). Answer `200 {"ok": true}` once the field is written. Any other status, or `{"ok": false}`, fails the run; the run shows your `message` (a string in the JSON body) when you send one. There is no retry: `X-Fx-Event-Id` is `{runId}:{nodeId}`, stable for the step, so you can recognise a repeat. It is never sent for a test run |
| `contact.updated` | A thread is assigned (to a user and/or a **team**) / status / priority changes, or its fields / tags / lifecycle stage change |
| `channel.updated` | A channel of your workspace was connected, paused or resumed, disconnected or restored, or its token stopped or started working again (the `ERROR` status). **Opt-in**: you receive nothing new unless you subscribe to it. `data` is `{ "channel": … }`, the same object as one `GET /channels` item (§5a), including disconnected channels; register the endpoint with `payloadVersion: 2` to also get `connectionState` |

### The envelope

```json
{
  "id": "wamid.HBg…",              // dedup key - idempotency handle (see per-event below)
  "type": "message.inbound",
  "workspaceId": "efd70bf3-…",
  "channelId": "31c4900f-…",
  "occurredAt": "2026-07-09T11:02:43Z",
  "data": { /* per-event, below */ }
}
```

`**data**` **per event**

* `**message.inbound**` - `id` = Meta wamid.

  ```json
  { "message": { /* MessageItem (§9.1) */ }, "contact": { /* ThreadItem (§9.1) */ } }
  ```

  For media messages the message object exposes an **absolute, API-key-authed** `mediaUrl` (`https://YOUR-FOUNDRYX-HOST/omnichannel/media/{id}`) and renames the media fields to `mimeType`, `filename`, `size`.
* `**message.outbound**` - `id` = `{messageId}:outbound` (stable across retries of the same delivery).

  ```json
  { "message": { /* MessageItem (§9.1) */ }, "contact": { /* ThreadItem (§9.1) */ }, "source": "api" }
  ```

  Same `MessageItem` and `ThreadItem` shapes as `message.inbound`. `message.deliveryStatus` is normally `QUEUED` at this point; the send outcome follows as a `message.status` event. Media messages carry the same **absolute, API-key-authed** `mediaUrl` and `mimeType`/`filename`/`size` as `message.inbound`. `source` is one of:

  | `source` | Meaning |
  |----|----|
  | `api` | Sent through the Gateway API with your API key (`POST /messages`) |
  | `inbox` | Sent by a person in the Foundryx inbox or the embedded conversation UI |
  | `broadcast` | Sent as part of a broadcast |
  | `workflow` | Sent by automation with no user attached (a workflow send node or any other automated send) |

  Unlike an inbound message, an outbound message has a sender, so `message.senderType`, `message.senderId` and `message.senderName` can be filled on `message.outbound`. For a send made with your API key, `senderId` is an `apikey:<id>` value (the key's id, not a person); for an inbox agent it is that user's id; for an embedded-UI agent `senderId` can be `null` and `senderExternalAgentId` carries the agent; for a workflow or broadcast both can be `null`. Do not assume a user id. For a voice message `mimeType` is `audio/ogg`, the type that is actually sent, and `GET` messages reports the same.

  One event per new outbound message. It does **not** fire for internal notes, reactions (those stay `message.reaction`), inbound messages, migrated/imported history, or workflow test sandbox sends. An idempotent `POST /messages` replay creates no new message and so no second event. A problem enqueueing this event never fails or undoes the send.
* `**message.note**` - `id` = `{messageId}:note` (the same on every delivery attempt: dedupe on it).

  ```json
  { "message": { /* MessageItem (§9.1), senderType SYSTEM, channelId null */ },
    "source": "workflow",
    "workflow": { "id": "wf_1", "name": "Site visit follow up", "runId": "run_1" } }
  ```

  There is no `contact` object on purpose: a note must not move your last message, unread count or reply window. The envelope `channelId` is the channel of the message or conversation that started the run, or `null` when the run had none (a tag or field trigger). A note is internal: never send it to the customer. Workflow test sandbox runs send nothing.

* `**message.status**` - `id` = `{messageId}:{deliveryStatus}` (one per transition).

  ```json
  { "messageId":"0a0d673d-…", "externalMessageId":"wamid…", "contactId":"b2ad5218-…",
    "deliveryStatus":"DELIVERED", "errorCode":null, "errorMessage":null,
    "pricing":{ "billable":true, "pricingModel":"pmp", "category":"utility", "type":"regular" } }
  ```

  `pricing` is Meta's pricing for that message, taken from the delivery receipt: `billable` (true/false), `pricingModel` (for example `pmp`), `category` (for example `utility`, `marketing`) and `type` (for example `regular`, `free_customer_service`); any field Meta did not send is `null`. The key is always present. It is `null` until a receipt carries pricing (so on the `SENT` event, and on every message sent before this change), and once stored it is repeated on later events for the same message. Meta may send it on a receipt that arrives late; the stored value is updated without a new event. Sum `pricing` per message yourself for usage.

  `deliveryStatus` is one of `SENT`, `DELIVERED`, `READ`, `FAILED`. `SENT` is emitted when Meta accepts the send and `FAILED` on a synchronous failure (Meta rejection or a local failure such as a media transcode error), with `errorCode`/`errorMessage` filled for `FAILED` only (both are `null` on `SENT`, `DELIVERED` and `READ`). On `FAILED`, `errorCode` is the provider's own code when it gave one (for example a Meta error code) and `null` otherwise, such as a local media failure; `errorMessage` is at most 300 characters. A temporary failure that Foundryx retries is not reported as `FAILED` and carries no error text to you. Normally a send ends in one `SENT` or one `FAILED` on `message.status`. Delivery is at-least-once, so the same event can arrive more than once: dedupe on the event id (`{messageId}:{deliveryStatus}`). While a message is being retried, `GET` messages can show a generic error text and an `errorCode` on it. Ignore any `deliveryStatus` value you do not recognise rather than failing the delivery. Each status is its own event (`{messageId}:SENT`, `{messageId}:FAILED`, ...); a later Meta `sent` receipt for the same message adds no second `SENT`. **If you already subscribe to `message.status` you now also receive `SENT` and sender-side `FAILED` events.** Delivery order across events is not guaranteed (each event is delivered and retried independently), so a `DELIVERED` can arrive before the `SENT` for the same message: never move a stored status backward (rank `SENT` < `DELIVERED` < `READ`), and treat `FAILED` as a terminal outcome.
* `**contact.erased**` - `id` = `{contactId}:erased`. Sent once per erase to every subscribed active endpoint for all channels of the workspace, and to the subscribed endpoints of the channels the contact had written on (each endpoint receives it once); the envelope `channelId` is `null`.

  ```json
  { "contactId":"b2ad5218-…", "erasedAt":"2026-11-04T09:30:00Z" }
  ```
* `**message.reaction**`

  ```json
  { "targetMessageId":"8dbc5265-…", "reactorType":"CONTACT", "emoji":"❤️", "removed":false }
  ```
* `**contact.updated**` - `id` = `{contactId}:{timestamp}:{suffix}` (`suffix` is a short random hex segment, not epoch-derived - two updates to the same contact within the same second still get distinct ids, so a dedup-on-`id` consumer never drops the second one as a replay of the first). Fires on assignment (user and/or **team** - `assignedTeamId`/`assignedTeamName` ride the same `ThreadItem`) / status / priority changes AND on any `language`/`countryCode`/`customFields`/`tags`/`lifecycle` change - always the full current `ThreadItem`, never a diff.

  ```json
  { "contact": { /* ThreadItem (§9.1) */ } }
  ```

  **`statusChange` (payload version 4, §3b)** says which chat was closed or opened:

  ```json
  { "contact": { /* ThreadItem (§9.1) */ },
    "statusChange": { "status": "CLOSED", "channelId": "ch_1", "source": "workflow", "runId": "run_1" } }
  ```

  It is present only when the change moved the conversation into closed (`status` `CLOSED`) or out of closed (`status` `OPEN`, also when it was snoozed from closed). Open to snoozed, snoozed to open, the same status sent again and every other change leave it out.

  | `source` | Means | `channelId` | `runId` |
  |----|----|----|----|
  | `workflow` | An Open or Close conversation step | The channel of the message or conversation that started the run, when it is this contact's; else `null` | The run |
  | `api` | `POST /contacts/{identifier}/conversation/open` or `/close` | `null` | `null` |
  | `user` | A person in the Foundryx dashboard or embedded inbox | `null` | `null` |
  | `inbound` | A customer message reopened a closed conversation | The channel the message came in on | `null` |

  Pick the chat with `statusChange.channelId`: the envelope `channelId` and `contact.channelId` stay the contact's latest channel, which can be another number. Endpoints below version 4 are sent nothing when a customer message reopens a conversation. That delivery is separate from `message.inbound` and the order is not guaranteed. After a retry, deliveries can arrive out of order: apply a `statusChange` only when its `occurredAt` is newer than the last one you applied.

### Headers on every webhook POST

| Header | Value |
|----|----|
| `Content-Type` | `application/json` |
| `User-Agent` | `Foundryx-Webhooks/1.0` |
| `X-Fx-Event-Id` | the envelope `id` |
| `X-Fx-Event-Type` | the event type |
| `X-Fx-Timestamp` | unix seconds (signed) |
| `X-Fx-Signature` | `sha256=<hex hmac>` |

### Verifying the signature (do this on every request)

The signature is `HMAC-SHA256(signingSecret, "{X-Fx-Timestamp}." + rawRequestBody)`, hex-encoded, prefixed `sha256=`. **Sign over the raw bytes** - do not re-serialize the parsed JSON. Reject if the timestamp is more than \~5 minutes old (replay guard).

**Node.js (Express):**

```js
const crypto = require('crypto');

// Mount with the RAW body so you hash the exact bytes Foundryx signed:
app.post('/webhooks/foundryx', express.raw({ type: 'application/json' }), (req, res) => {
  const ts  = req.get('X-Fx-Timestamp');
  const sig = req.get('X-Fx-Signature') || '';
  const expected = 'sha256=' + crypto
    .createHmac('sha256', process.env.FX_WEBHOOK_SECRET)   // whsec_…
    .update(ts + '.' + req.body)                           // req.body is a Buffer
    .digest('hex');

  const ok = sig.length === expected.length &&
             crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(expected));
  if (!ok) return res.sendStatus(401);
  if (Math.abs(Date.now() / 1000 - Number(ts)) > 300) return res.sendStatus(401);

  const event = JSON.parse(req.body.toString());
  // TODO: dedup on event.id, then enqueue for async processing
  res.sendStatus(200);   // ack fast - heavy work goes on a queue
});
```

**Python (FastAPI):**

```python
import hmac, hashlib, time
from fastapi import FastAPI, Request, HTTPException

SECRET = b"whsec_…"

@app.post("/webhooks/foundryx")
async def receive(request: Request):
    raw = await request.body()
    ts  = request.headers.get("X-Fx-Timestamp", "")
    sig = request.headers.get("X-Fx-Signature", "")
    expected = "sha256=" + hmac.new(SECRET, f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(401)
    if abs(time.time() - float(ts or 0)) > 300:
        raise HTTPException(401)
    # dedup on the JSON "id", enqueue, then:
    return {"ok": True}
```

### Delivery guarantees, retries, auto-disable

* **Success** = your endpoint returns HTTP `2xx` within **10 seconds**.
* **One delivery attempt waits at most 10 seconds in total** (connecting, sending and waiting for your answer together), then counts as a failed attempt and follows the retry schedule below.
* **Only the status code decides success.** The response body is not used, so answer `2xx` quickly and do the work afterwards.
* **At-least-once**: retries mean you may see the same event `id` more than once - **be idempotent**.
* **Retry backoff**: \~1m, 5m, 25m, 1h, 6h (max **6 attempts**) then dead-letter.
* **Auto-disable**: after 10 consecutive dead-lettered events the endpoint flips to `AUTO_DISABLED`; re-enable it with `POST /webhooks/{id}/enable` or from the dashboard, which sets `status` back to `ACTIVE`, resets `consecutiveFailures` to `0` and clears `disabledReason`.
* One successful delivery resets `consecutiveFailures` to `0`, so only an unbroken run of failures disables an endpoint.
* Only an `ACTIVE` endpoint gets events: while it is `DISABLED` or `AUTO_DISABLED` no event is queued for it, and none is replayed after it is re-enabled.
* While a workspace is trashed, its tenant is suspended or the service is off for it, no event is queued, and queued retries end failed. Those events are not sent later, even after the workspace is back.
* Webhook delivery is fully isolated - a slow/broken consumer never blocks an inbound WhatsApp message.
* A **delivery log** is available in the dashboard (per-attempt status, response code, latency, error) for debugging, and with your API key through `GET /webhooks/{id}/deliveries` (below).

### Registering your callbacks - `/api/v1/omnichannel/webhooks`

**You can manage your own endpoints with just your API key.** An endpoint you register with your API key covers **every channel of your workspace**, including channels connected later; you can never see or touch another workspace's.

| Method | Path | Purpose |
|----|----|----|
| GET | `/api/v1/omnichannel/webhooks` | List your endpoints (secrets never echoed) |
| POST | `/api/v1/omnichannel/webhooks` | Register one for all channels → returns the signing secret **once** |
| PATCH | `/api/v1/omnichannel/webhooks/{id}` | Change name / url / events / payloadVersion |
| POST | `/api/v1/omnichannel/webhooks/{id}/rotate` | New signing secret (returned once) |
| POST | `/api/v1/omnichannel/webhooks/{id}/enable` \| `/disable` | Pause / resume delivery (`409 endpoint_paused_by_staff` on enable when staff paused it) |
| DELETE | `/api/v1/omnichannel/webhooks/{id}` | Remove it |
| GET | `/api/v1/omnichannel/webhooks/{id}/deliveries` | Delivery history of the endpoint (below) |

```bash
curl -X POST https://YOUR-FOUNDRYX-HOST/api/v1/omnichannel/webhooks \
  -H "Authorization: Bearer fxw_live_…" -H "Content-Type: application/json" \
  -d '{"name":"prod","url":"https://api.acme.com/webhooks/foundryx",
       "events":["message.inbound","message.status","message.reaction","contact.updated"]}'
```

```json
{ "endpoint": { "id": "…", "url": "https://api.acme.com/webhooks/foundryx",
                "events": ["message.inbound","…"], "status": "ACTIVE", … },
  "signingSecret": "whsec_…" }
```

Each endpoint reads `status` (`ACTIVE`, `DISABLED` or `AUTO_DISABLED`), `consecutiveFailures` (the current run of failed events) and `disabledReason` (why it is not `ACTIVE`, `null` otherwise).

**Payload version (§3b).** `POST` and `PATCH` accept an optional `payloadVersion` (a JSON integer, `1` to `4`) that chooses the body shape of this endpoint's deliveries. Left out on `POST`, the endpoint gets version 1; left out or `null` on `PATCH`, it stays as it is. Any other value answers `422 invalid_request` and nothing changes. Endpoints registered before 2026-11-18 stay on version 1. The endpoint item shows `payloadVersion` only when you call with `X-Fx-Api-Version: 2`; a version 1 endpoint then reads `1`.

> **`signingSecret` is shown once.** Store it before you close the response - there is no endpoint that returns it again, only `/rotate`, which invalidates the old one immediately. Deploy the new secret **before** rotating or you will reject your own deliveries.

The URL is validated at registration: **https only**, no `localhost`, no private/reserved IPs (including anything a hostname resolves to). A rejection is `422 invalid_request` with the reason. Unknown event names are rejected the same way.

**All channels, one URL.** The registration has no channel field (a `channelId` in the body is ignored). The endpoint reads `channelId: null` and receives the events of every channel of your workspace, of every channel type, including anonymous web chat text and the unverified `visitorProfile` (§9.1). Use the envelope's `channelId` to tell numbers apart. Registering needs at least one active channel, otherwise `409 no_active_channel` and nothing is saved. A workspace holds at most 10 all-channels endpoints (an 11th is `422 invalid_request`); the per-channel limit is unchanged, so one event reaches at most 20 endpoints. An endpoint created per channel in the Foundryx dashboard keeps its `channelId` and receives only that channel's events. Two endpoints with the same URL are two registrations: an event both cover is delivered once to each, with that endpoint's own signature. `GET /webhooks` with your key lists both kinds. Existing endpoints are not converted: to cover all channels, delete it and register again, which gives a new secret.

`contact.updated` goes once to an all-channels endpoint for each change, and its envelope `channelId` is the contact's latest channel, or `null` when the contact has no current channel, because it has never messaged or that channel no longer exists. In that case the contact's `channelType` still reads `WHATSAPP`, so do not rely on it, and do not send with a `null` `channelId`: take one from `GET /channels`. A per-channel endpoint receives `contact.updated` only for the contact's latest channel.

**Which key owns an endpoint.** The key that last changed an endpoint owns it: registering, a PATCH with a real change, a rotation, or enabling a paused one makes that key the owner. A disable, a delete and every action by staff leave the owner alone, and a request that changes nothing moves nothing.

**When a key is revoked.** When staff revoke a key they may also pause the endpoints it owns and switch off the incoming webhooks and automations made with it, or keep them all. `disabledReason` on each paused endpoint says the API key that registered it was revoked. Resume one with `POST /webhooks/{id}/enable` using another live key, and resume only the endpoints you recognise. After a rotation, do this with the new key. A key's own disable can be resumed by a key, except on an endpoint disabled before 2026-11-02, which reads as a staff pause. A pause set by staff cannot be undone with a key: enable, PATCH, rotate and DELETE answer `409 endpoint_paused_by_staff`, and only staff resume it. Registering, or a PATCH, rotate, enable or disable, made with a key that is revoked meanwhile answers `401` and changes nothing; a DELETE under way may still land.

#### Delivery history - `GET /api/v1/omnichannel/webhooks/{id}/deliveries`

The deliveries of one of your own endpoints, newest first (2026-11-18). One item is one event sent to the endpoint, with its retries.

Query params: `status` (`PENDING|SUCCESS|FAILED`, any case), `limit` (1-200, default 50), `before` (the `nextBefore` of the previous page).

```json
{ "data": [ { "id": "9b1c…", "eventId": "evt_…", "eventType": "message.inbound",
              "status": "FAILED", "attemptCount": 6, "responseStatus": 500, "responseMs": 412,
              "error": "Consumer returned 500.", "lastAttemptAt": "2026-11-18T03:10:00Z",
              "nextAttemptAt": null, "createdAt": "2026-11-17T21:02:11Z" } ],
  "nextBefore": "9b1c…" }
```

* `eventId` is the envelope `id` (and the `X-Fx-Event-Id` header) your endpoint received; `status` is `PENDING` while retries remain, `SUCCESS` or `FAILED` (dead-lettered) after; `attemptCount` is the number of attempts so far; `lastAttemptAt` is the latest attempt and `nextAttemptAt` the next retry (`null` when none is due); `responseStatus` is your endpoint's HTTP answer (`null` when none came back) and `error` a short reason, which never names a host.
* The event body and the signing secret are never returned.
* Paging: `nextBefore` is set when the page is full; pass it as `before` for older rows. A short page is the last one (`nextBefore: null`). A `before` that is not a delivery of this endpoint answers `422 invalid_request`.
* An unknown endpoint id, or one of another workspace, answers `404 not_found`. A bad `status` or `limit` answers `422 invalid_request`.

An operator can also manage these from the Foundryx dashboard, where a per-attempt **delivery log** is available for debugging.

---

## 8. Media

### `GET /omnichannel/media/{messageId}`

Fetch the binary for a media message. **Accepts your API key** (or an agent session). Workspace-scoped; streamed same-origin (no bucket redirect).

```bash
curl -L https://YOUR-FOUNDRYX-HOST/omnichannel/media/8dbc5265-… \
  -H "Authorization: Bearer fxw_live_…" -o file.bin
```

* Response headers: `Content-Security-Policy: sandbox`, `X-Content-Type-Options: nosniff`, `Cache-Control: private, max-age=300`.
* Unknown message / no media → `404`. No/invalid auth → `401`. Service disabled, or an API key whose tenant is suspended or archived or whose workspace is trashed → `403` with a plain `{"detail": "..."}` body (not the `/api/v1` error envelope). A session user of a suspended tenant also gets `403`. During that time a `mediaUrl` fetch with your key fails the same way, even for media you already received a link to; a signed link (below) keeps working until it expires.
* When the file cannot be read from storage for a moment, it answers `503` with a `Retry-After: 5` header and the plain body `{"detail": "The file is temporarily unavailable. Please try again."}` (not the `/api/v1` error envelope). Wait that long and fetch again.
* In a `message.inbound` webhook the media message's `mediaUrl` is already the absolute form of this URL - just add your `Authorization` header when you fetch it.

### Two ways in: Bearer, or a signed link

Which one you get depends on the shape you asked for:

| | `mediaUrl` - **default** shape (§9.1) and webhooks | `message.url` - **`?format=rio`** only (§9.2) |
|----|----|----|
| Form | `/omnichannel/media/{id}` - **relative** path (absolute in webhooks) | `https://…/omnichannel/media/{id}?exp=…&sig=…` |
| Auth | **your API key in `Authorization`** | the signature IS the auth - no header |
| Lifetime | as long as the key is valid | **expires** (`media_signed_url_ttl_seconds`, default **1 hour**) |
| Clickable in a browser? | **No** - a bare `<img src>` will fail | Yes |

> **Default shape: you must fetch the bytes yourself with the Bearer.** `mediaUrl` is a path to join onto your Foundryx origin, and an `<img src="…">` cannot carry an `Authorization` header - fetch it and render a blob/data URL. In a `message.inbound` **webhook** the same field is already absolute (still Bearer-authed).
>
> **`?format=rio` only: `message.url` is pre-signed and clickable.** Use it when you want a link that opens in a plain browser tab. The HMAC binds the exact message id, so it can't be re-pointed.

> **⚠️ Never persist `message.url`.** It is a **capability URL with an expiry**, not a stable address. Store the message id and re-read when you need a fresh link. Saving it renders fine today and returns `401 "Invalid or expired media link."` tomorrow. Anyone holding an unexpired link can fetch that one blob without a key - treat it as a short-lived secret, keep it out of logs and client caches.

---

## 9. Reference - object shapes

**There are two families, and which one you get depends on the route:**

| Family | Where it appears | Style |
|----|----|----|
| **§9.1 `MessageItem` / `ThreadItem`** | the **default** everywhere - read endpoints (§6, §6a), **webhook** payloads (§7), comment-create | Foundryx-shaped - `id`, `senderType`, flat fields, ISO-8601 `Z` datetimes |
| **§9.2 `MessageObject` / `ContactObject`** | **only** under `?format=rio` (§6b) | respond.io-shaped - `messageId`, `traffic`, nested `message{}`, epoch ints, a few snake_case keys |

**If you are not using `?format=rio`, you only need §9.1** - it is the shape on every surface, so one internal type covers reads and webhooks alike. §9.2 exists for respond.io migrations; §9.3 maps the two.

---

### 9.1 Default shapes (reads + webhooks)

#### `MessageItem`

The default message shape: `GET /contacts/{identifier}/messages` (inside `data[]`), `GET …/messages/{messageId}`, the comment-create route (§6a), and `message.inbound` webhooks as `data.message`.

```jsonc
{
  "id": "…",                    // Foundryx durable id (use for reactions / correlation)
  "contactId": "…",
  "channelId": "…",
  "channelType": "WHATSAPP",    // WHATSAPP | FACEBOOK | INSTAGRAM | WEBCHAT (plan 32 / A7a, plan 34 / A7b)
  "senderType": "CONTACT",      // AGENT | CONTACT | SYSTEM
  "senderId": null,             // outbound: a user id, or "apikey:<id>" for an API send (also on message.outbound)
  "senderName": null,
  "messageType": "IMAGE",       // TEXT|TEMPLATE|IMAGE|VIDEO|AUDIO|VOICE|DOCUMENT|
                                //   STICKER|INTERACTIVE|INTERACTIVE_REPLY|BUTTON|LOCATION|CONTACTS|UNSUPPORTED
  "body": "caption or text",
  "mediaUrl": "/omnichannel/media/…",  // absolute + authed in the inbound webhook
  "mediaMime": "image/png",     // webhook renames → mimeType
  "mediaFilename": "receipt.png", // webhook renames → filename
  "mediaSize": 20345,           // webhook renames → size
  "voice": false,
  "mediaUnavailable": false,    // true = a Messenger/Instagram inbound attachment whose CDN link expired before we could fetch it (plan 32 / A7a); the message still lands, there is just no blob - render a muted placeholder, not an error
  "payload": { … },             // structured def for interactive/location/contacts/template
  "reactions": [ { "emoji":"❤️", "reactorType":"CONTACT", "reactor":"+6012…" } ],
  "externalMessageId": "wamid…",// Meta wamid; null until the send lands, or when the channel accepted the send without returning an id
  "deliveryStatus": "DELIVERED",// QUEUED|SENT|DELIVERED|READ|FAILED
  "errorCode": null,
  "errorMessage": null,
  "pricing": null,              // Meta pricing once a receipt carried it: { "billable": true, "pricingModel": "pmp", "category": "utility", "type": "regular" }; null for inbound and older messages (default shape only, `?format=rio` has none)
  "replyTo": { "id":"…", "body":"…", "senderType":"…", "senderName":"…" },
  "createdAt": "2026-07-09T11:02:43Z",
  // Payload version 2 only (§3b) - absent at version 1:
  "sender": {                   // who sent it
    "type": "API",              // CUSTOMER | AGENT | SYSTEM | API | WORKFLOW | BROADCAST
    "externalId": "ecohub:user-42", "displayName": "Aisyah Lim", "avatarUrl": null,  // API: your `sender` (§4 "Who wrote it"), else null
    "userId": null              // AGENT: the staff user id (an inbox agent); embed agents show only displayName/avatarUrl
  },
  // Payload version 3 and up (§3b) - absent at versions 1 and 2:
  "referral": {                 // the Meta ad this message came from; null for any other message. Every key but `platform` is null when Meta did not send it
    "platform": "whatsapp",     // whatsapp | messenger | instagram
    "sourceType": "ad",         // ad | post
    "adId": "120330000000000000", "postId": null,  // adId is the ad id (WhatsApp: Meta's source_id of an ad); postId when the click came from a post
    "ctwaClid": "AfXy…",        // WhatsApp click id, for Meta's Conversions API; null for a Status ad
    "ref": null, "source": null, "type": null,  // Messenger / Instagram referral fields
    "sourceUrl": "https://fb.me/…", "headline": "…", "body": "…", "adTitle": null,
    "mediaType": "image",       // image | video
    "imageUrl": null, "videoUrl": null, "photoUrl": null, "thumbnailUrl": null
  }
}
```

#### `ThreadItem` (the default contact shape; also the `contact` in webhooks)

```jsonc
{
  "id": "b2ad5218-…",           // this is the contactId
  "workspaceId": "…", "tenantId": "…",
  "name": "Jayson",              // derived display name (first + last, else phone)
  "firstName": "Jayson", "lastName": "Teh",
  "phone": "+60166753328", "email": null, "avatarUrl": null,
  "language": "en-US",           // BCP-47 tag, or null
  "countryCode": "MY",           // ISO-3166 alpha-2, upper-cased, or null
  "assignedUserId": null, "assignedUserName": null,
  "assignedTeamId": null, "assignedTeamName": null,  // a core Team id/name, or null
  "status": "OPEN",             // OPEN | SNOOZED | CLOSED
  "priority": "MEDIUM",
  "channelId": "…", "channelType": "WHATSAPP",  // WHATSAPP | FACEBOOK | INSTAGRAM | WEBCHAT
  "cswExpiresAt": "2026-07-10T11:02:43Z",   // WhatsApp-ONLY window mirror - null on FACEBOOK/INSTAGRAM/WEBCHAT (see below)
  "windowExpiresAt": "2026-07-10T11:02:43Z",     // this contact's window on ITS channel type (plan 32 / A7a); always null on WEBCHAT (plan 34 / A7b - no window at all)
  "humanAgentExpiresAt": null,                   // Messenger/Instagram only - the extended 7-day window; always null on WhatsApp and WEBCHAT
  "visitorLastSeenAt": null,                     // WEBCHAT only (plan 34 / A7b) - the visitor's last session/message/socket-connect instant; null on every other channel type and on a web chat visitor never seen
  "visitorProfile": null,                        // WEBCHAT only (plan 34 / A7b) - {name?, email?, phone?} the visitor typed into the pre-chat form. UNVERIFIED self-declared input, never matched on (§12a.4); null elsewhere
  "lastIncomingMessageAt": "…", "lastMessageAt": "…", "lastMessagePreview": "yeah",
  "unreadCount": 2,
  "customFields": { "orderId": "ORD0001", "source": "Ads" },  // keyed by your workspace's registered field keys
  "tags": [ { "id": "…", "name": "VIP", "emoji": "⭐", "color": "amber" } ],
  "lifecycle": { "statusId": "…", "key": "hot_lead", "label": "🔥 Hot Lead",
                 "color": "orange", "isWon": false, "isLost": false },  // or null before any stage is set
  "createdAt": "…",
  // Payload version 2 only (§3b) - the next four keys are absent at version 1:
  "windowOpen": true,            // the standard window of `channelId` is open (always true on WEBCHAT)
  "allowedSendTypes": ["ANY"],   // what an API key may send on `channelId` now: ["ANY"] | ["TEMPLATE"] | [] (nothing)
  "windowReason": "OPEN",        // OPEN | CLOSED | HUMAN_AGENT_ONLY | NO_WINDOW (web chat)
  "windows": [                   // one entry per channel identity of this contact (each WhatsApp number on its own)
    { "channelId": "…", "channelType": "WHATSAPP", "windowOpen": true,
      "windowExpiresAt": "2026-07-10T11:02:43Z", "humanAgentExpiresAt": null, "allowedSendTypes": ["ANY"] }
  ]
}
```

**Window state (version 2).** The four version 2 keys answer "what can my API key send right now" without you redoing the window rules. The top-level values describe the thread's current `channelId`; `windows[]` lists every channel the contact can be reached on (channels that were disconnected are left out). They are computed for an API-key sender: on Messenger/Instagram inside only the 7-day human-agent window, `windowReason` is `HUMAN_AGENT_ONLY` and `allowedSendTypes` is `[]`, because a send through this API is never a human agent. WhatsApp outside its 24h window is `CLOSED` with `["TEMPLATE"]`; Messenger/Instagram outside every window is `CLOSED` with `[]`; web chat is always `NO_WINDOW` with `["ANY"]`. WhatsApp entries use each number's own window: when a customer wrote to number A, number B stays `CLOSED` until they write to B. `cswExpiresAt` and `windowExpiresAt` keep their exact meaning.

`cswExpiresAt` tells you whether free-form is currently allowed on a **WhatsApp** contact - if it's in the past, you must send a template to re-engage. It is on the `?format=rio` shape too (§9.2 `ContactObject`). It keeps this EXACT, WhatsApp-only meaning forever (plan 32 / A7a) - it reads `null` for a Messenger/Instagram/web chat contact even though a Messenger/Instagram contact has its own window. `windowExpiresAt` generalizes the same "is free-form currently allowed" question to every channel type (for a WhatsApp contact it carries the identical instant as `cswExpiresAt`); `humanAgentExpiresAt` is the Messenger/Instagram-only extended window - it has no template re-engagement, and a send through THIS Gateway API is always refused outside `windowExpiresAt` regardless of `humanAgentExpiresAt` (§4.1 note, `409 messaging_window_closed`) since the Gateway can never claim to be a human agent. **A web chat contact (plan 34 / A7b) has no window at all** - `cswExpiresAt`, `windowExpiresAt` and `humanAgentExpiresAt` are all `null` and a free-form send is never refused for window reasons; `visitorLastSeenAt` is the presence fact that stands in for a window on that channel type (never an authorization gate - see §4.1).

`customFields`, `tags` and `lifecycle` reflect **your workspace's own configuration** (custom fields, tags and the lifecycle pipeline are all managed in the Foundryx dashboard, per workspace). `customFields` carries only currently-registered keys - a value for a field you later delete stops appearing. `lifecycle` is `null` only for a contact that predates your workspace's lifecycle graph; every contact created from here on always carries one.

---

### 9.2 respond.io shapes (`?format=rio` only)

#### `MessageObject` - `?format=rio`

Returned by `GET /contacts/{identifier}/messages?format=rio` (inside `items[]`) and `GET …/messages/{messageId}?format=rio`.

```jsonc
{
  "messageId": "099e061a-…",            // Foundryx durable id (use for reactions / correlation)
  "channelMessageId": "wamid.HBg…",     // Meta's wamid, null until the send lands, or when the channel accepted the send without returning an id
  "contactId": "fd5d6b58-…",
  "channelId": "31c4900f-…",
  "channelType": "WHATSAPP",            // WHATSAPP | FACEBOOK | INSTAGRAM | WEBCHAT (plan 32 / A7a, plan 34 / A7b)
  "traffic": "incoming",                // incoming | outgoing  (see sender.source for notes)
  "timestamp": 1783172100,              // epoch SECONDS - present on EVERY message, in + out
  "message": {
    "type": "image",                    // text|image|video|audio|voice|document|sticker|
                                        //   interactive|interactive_reply|location|
                                        //   contacts|template|unsupported
    "text": null,                       // body of a TEXT-family message; null for media
    "url": "https://…/omnichannel/media/85c3fd9e-…?exp=…&sig=…",  // signed, see §8
    "caption": "Your receipt",          // a media message's body lives HERE, not in text
    "filename": "receipt.png",
    "mimeType": "image/png",
    "size": 39934,
    "payload": { … },                   // structured def - see below
    "messageTag": null,
    "mediaUnavailable": null            // Foundryx extension - true/false only on a message that WAS media (an expired Messenger/Instagram CDN link never got fetched); null for a message that was never media in the first place
  },
  "status": [                           // delivery state; EMPTY for inbound
    { "value": "delivered", "timestamp": 1783172100, "message": null, "code": null }
  ],
  "sender": {
    "source": "user",                   // user (agent) | contact | system (internal note)
    "userId": "a533e094-…",             // set when source=user
    "teamId": null
  },
  "reactions": [ { "emoji": "👍", "reactorType": "AGENT", "reactor": "agent-1" } ],
  "replyTo": { "messageId": "…", "text": "…", "senderType": "CONTACT", "senderName": null }
}
```

Notes that bite if you miss them:

* **`timestamp` is the time key.** `status[]` is populated only once a delivery receipt exists and is **always empty for inbound** - never order on it.
* **`status[].value`** ∈ `pending | sent | delivered | read | failed`. On `failed`, `status[].message` is the free-text reason and **`status[].code` is Meta's numeric code** (e.g. `131047` re-engagement required, `131026` undeliverable) - branch on `code`, not on the message text, which is localised and unstable.
* **`status[].timestamp` is NOT the receipt time.** We don't record per-receipt times, so it equals the item's top-level `timestamp` (the message's creation time). Computing send→delivered latency from the two will always give `0`.
* **`message.type`** is lowercase. Two easily-missed values: `voice` is distinct from `audio` (a WhatsApp voice note is `"voice"`, so no separate boolean is needed), and **`interactive_reply`** is what you receive when a customer taps an interactive reply button or picks a list row - a different type from the `interactive` message you sent. Handle it explicitly; after plain text it's the most common inbound event.
* **`message.payload`** carries what cannot survive flattening into text, by type:
  * `interactive` → `{ kind, body, header?, footer?, buttons[] | sections[] | cta }`
  * `interactive_reply` → WhatsApp `{ kind: "button" | "list", id, title, description }`; Messenger and Instagram `{ kind: "quick_reply" | "postback", id, title }`. The tapped title is `text` in the `?format=rio` shape and `body` in the default shape. On WhatsApp `replyTo` names the message that carried the buttons.
  * `button` → `null`: a tap on a WhatsApp template quick-reply button arrives as messageType `BUTTON` (`button` in this shape) with no `payload`; the button's text is `text` here and `body` in the default shape.
  * `location` → `{ lat, lng, name, address }`
  * `contacts` → the contact-card array
  * `template` → the template binding
  * `null` for plain text/media. **`text` on an interactive/location message is a lossy human-readable summary - read `payload` for the real structure.**
* **`sender.source: "system"`** = an internal note (§6a), never delivered to the customer, even though `traffic` reads `"outgoing"`.
* **`message.mediaUnavailable: true`** means a Messenger/Instagram inbound attachment's short-lived CDN link expired before Foundryx could fetch it - the message still lands (never dropped), `message.url` is absent, and you should render a muted "media unavailable" placeholder rather than treating it as an error. It is `false` for media that fetched fine, and `null` for a message that was never media.
* Ids are **UUID strings**, not respond.io's int64 - the one unavoidable deviation from parity.

#### `ContactObject` - `?format=rio`

The `?format=rio` rendering of a contact. "The contact IS the thread."

```jsonc
{
  "id": "b2ad5218-…",                  // this is the contactId
  "firstName": "Jayson", "lastName": "Teh",
  "phone": "+60166753328",
  "email": null,
  "profilePic": null,
  "status": "open",                    // open | snoozed | closed  (LOWERCASE on read)
  "assignee": { "id": "…", "firstName": "…", "lastName": null, "email": "…" },
  "custom_fields": [ { "name": "orderId", "value": "ORD0001" }, { "name": "source", "value": "Ads" } ],   // snake_case, respond.io parity
  "created_at": 1783173900,            // epoch SECONDS, snake_case - respond.io parity
  "cswExpiresAt": "2026-07-10T11:02:43Z",  // Foundryx extension - ISO-8601 Z, WhatsApp-ONLY, or null
  "windowExpiresAt": "2026-07-10T11:02:43Z",  // Foundryx extension - this contact's window on ITS channel type
  "humanAgentExpiresAt": null,             // Foundryx extension - Messenger/Instagram only, else null
  "visitorLastSeenAt": null,                // Foundryx extension - WEBCHAT only (plan 34 / A7b), else null
  "visitorProfile": null,                   // Foundryx extension - WEBCHAT only, UNVERIFIED pre-chat {name?, email?, phone?} (§12a.4), else null
  "language": "en-US", "countryCode": "MY",
  "tags": ["VIP"],                       // bare names, not the {id,name,emoji,color} objects the default shape uses
  "lifecycle": "🔥 Hot Lead",            // the stage's LABEL text (emoji included), or null
  "isBlocked": false,
  "assignedTeamId": null, "assignedTeamName": null   // Foundryx extension - core Team id/name, or null
}
```

* **`cswExpiresAt` decides free-form vs template on WhatsApp** - if it is in the past or `null`, a free-form send will be refused with `409 csw_window_closed` and only an approved template re-engages. This is a Foundryx field with no respond.io equivalent, so it follows the house ISO-8601 `Z` convention rather than the epoch ints beside it. It stays `null` for a Messenger/Instagram/web chat contact (plan 32 / A7a, plan 34 / A7b) - use `windowExpiresAt`/`humanAgentExpiresAt` there instead (§4.1, §9.1); a web chat contact has no window at all, so both of those are `null` too - use `visitorLastSeenAt` as a presence signal instead.
* `custom_fields` and `created_at` are **snake_case on purpose** - respond.io spells them that way and this object mirrors respond.io exactly. Everything else is camelCase.
* `language`, `countryCode` mirror the default shape exactly (same values, same rules). `tags` is a bare list of NAMES (not the `{id,name,emoji,color}` objects the default shape carries - respond.io has no id/emoji/color concept for tags). `lifecycle` collapses the default shape's `{statusId,key,label,...}` object down to just the stage's **label text** (the emoji lives in the label, e.g. `"🔥 Hot Lead"`) - if you need the stable `key` or the won/lost flags, use the default shape. `isBlocked` is a respond.io concept we do not model - always `false`.
* `priority`, `channelId`, `channelType`, `windowExpiresAt`, `humanAgentExpiresAt`, `visitorLastSeenAt`, `visitorProfile`, `unreadCount`, `lastMessageAt`, `lastIncomingMessageAt`, `lastMessagePreview`, `assignedTeamId` and `assignedTeamName` are **Foundryx extensions** on this shape (respond.io has no equivalent). They are carried so `?format=rio` loses nothing versus the default - an inbox list needs `unreadCount` and `lastMessagePreview`. `assignedTeamId`/`assignedTeamName` are a core Team - BY ID ONLY on write (§6a); `assignedTeamName` is `null` on a foreign/deleted team, same as the default shape. `channelType` now also carries `FACEBOOK`/`INSTAGRAM`/`WEBCHAT` (plan 32 / A7a, plan 34 / A7b). `visitorLastSeenAt` is `null` on every channel type but `WEBCHAT` (plan 34 / A7b).
* **`sender.teamId`** on a `MessageObject` (§9.2 above) is deliberately always `null` - it is a message-level concept (which team sent this specific message) distinct from the conversation-level `assignedTeamId` here, and is out of scope.

---

### 9.3 Field map - default (§9.1) ⇄ `?format=rio` (§9.2)

Only needed if you use `?format=rio`, or are porting a respond.io integration onto the default shape.

**Message**

| default `MessageItem` | `?format=rio` `MessageObject` |
|----|----|
| `id` | `messageId` |
| `createdAt` (ISO) | `timestamp` (epoch **seconds**) |
| `senderType` `AGENT`/`CONTACT`/`SYSTEM` | `traffic` (`outgoing`/`incoming`/`outgoing`) + `sender.source` (`user`/`contact`/`system`) - **`sender.source` is the faithful one** |
| `senderId` | `sender.userId` |
| `senderName` | - (resolve from your own user directory, or read the webhook) |
| `messageType` (UPPER) | `message.type` (lower) |
| `body` (text) | `message.text` |
| `body` (media caption) | `message.caption` |
| `mediaUrl` (relative, Bearer) | `message.url` - absolute + pre-signed, no header, **expires in 1h** (§8) |
| `mediaMime` / `mediaFilename` / `mediaSize` | `message.mimeType` / `message.filename` / `message.size` |
| `voice: true` | `message.type === "voice"` |
| `payload` | `message.payload` |
| `pricing` (object or null) | none: `?format=rio` has no `pricing` |
| `mediaUnavailable` | `message.mediaUnavailable` (same - Foundryx extension, plan 32 / A7a) |
| `reactions[]` | `reactions[]` (identical) |
| `replyTo.id` / `.body` | `replyTo.messageId` / `.text` |
| `externalMessageId` | `channelMessageId` |
| `deliveryStatus` (single, UPPER) | `status[]` (array, lower) - take the last element's `value` |
| `errorCode` / `errorMessage` | `status[].code` / `status[].message` |

**Contact**

| default `ThreadItem` | `?format=rio` `ContactObject` |
|----|----|
| `id`, `phone`, `email` | same |
| `firstName`, `lastName` | same (`name` is a derived convenience field with no rio equivalent) |
| `avatarUrl` | `profilePic` |
| `status` (UPPER) | `status` (lower) |
| `assignedUserId` / `assignedUserName` | `assignee.id` / `assignee.firstName` |
| `assignedTeamId` / `assignedTeamName` | `assignedTeamId` / `assignedTeamName` (same - Foundryx extension, no respond.io equivalent) |
| `language`, `countryCode` | same |
| `customFields` (`{key: value}`) | `custom_fields` (`[{name, value}]`, snake_case) |
| `tags` (`[{id,name,emoji,color}]`) | `tags` (bare `[name]`) |
| `lifecycle` (`{statusId,key,label,color,isWon,isLost}` \| `null`) | `lifecycle` (the stage's `label` text, or `null`) |
| `cswExpiresAt` | `cswExpiresAt` (same, ISO `Z`, WhatsApp-only) |
| `windowExpiresAt` / `humanAgentExpiresAt` | `windowExpiresAt` / `humanAgentExpiresAt` (same - Foundryx extension) |
| `visitorLastSeenAt` | `visitorLastSeenAt` (same - Foundryx extension, `WEBCHAT`-only presence fact, plan 34 / A7b) |
| `visitorProfile` | `visitorProfile` (same - Foundryx extension, `WEBCHAT`-only UNVERIFIED pre-chat values, plan 34 / A7b) |
| `createdAt` (ISO) | `created_at` (epoch seconds, snake_case) |
| `channelId`, `channelType`, `priority`, `unreadCount`, `lastMessageAt`, `lastIncomingMessageAt`, `lastMessagePreview` | same - Foundryx extensions carried on both shapes (respond.io has no equivalent); `channelType` ∈ `WHATSAPP`\|`FACEBOOK`\|`INSTAGRAM`\|`WEBCHAT` |

**Envelopes**

| Before | Now |
|----|----|
| `{ contactId, data[], nextBefore }` | `{ items[], pagination: { next, previous } }` |
| `{ data[], total, page, pageSize }` | `{ items[], pagination: { next, previous } }` |
| `?before=<id>` only | `?before=<id>` (older) **and** `?after=<id>` (newer) |


---

## 10. Error reference (Consumer Gateway API)

All errors: `{ "error": { "code": "...", "message": "...", "details"?: ... } }`.

| Code | HTTP | Meaning / fix |
|----|----|----|
| `invalid_api_key` | 401 | Missing/bad/revoked key. |
| `service_not_enabled` | 403 | Omnichannel not active for your tenant, the tenant is suspended or archived, or the key's workspace is trashed - contact the operator. The key works again once restored. |
| `invalid_request` | 422 | An unknown `X-Fx-Api-Version` header or webhook `payloadVersion` (§3b), a body over the size limit ("Request body is too large."), malformed body / failed validation (`details` has specifics; on `/workflows` also a bad `cursor`, `limit` or `inputs`, more than 200 workflows or nodes, and on `PUT /business-hours` `details.fieldErrors` keyed `timezone` / `windows`), a reaction refused for its channel (§4), or a `replyToMessageId` that is not found for this contact, is not a string, or is sent with a reaction (§4). On a contact PATCH, `details` is a `{field: message}` map keyed `language`, `countryCode`, `customFields.<key>`, `tags`, `lifecycle`, `assignedTeamId` (unknown/foreign/inactive team) or `assignedUserId` (not a member of the team you sent) - identifies exactly which part of the payload failed. **Nothing is written on this error**, even the parts of the payload that were valid. |
| `invalid_recipient` | 422 | `to` isn't a usable phone number, or (plan 32 / A7a, plan 34 / A7b) an `id:`/`psid:`/`igsid:`/`webchat:` value that resolves no contact on the chosen channel. Never creates a contact for these four prefixes. |
| `invalid_channel` | 422 | (plan 32 / A7a) The `channelId` you sent is unknown, inactive, or belongs to another workspace. |
| `reply_channel_mismatch` | 422 | `replyToMessageId` quotes a message that was sent on another channel than the one resolved for this send. Nothing is sent; pass the quoted message's `channelId` (see §4 "Replying to a message"). |
| `channel_required` | 422 | `channelId` was omitted and the workspace has more than one active WhatsApp channel (or no active WhatsApp channel and more than one other active channel), on `POST /messages` and `GET /templates`. Nothing is sent; pass `channelId` (see `GET /channels`) and retry with the same `Idempotency-Key`. |
| `endpoint_paused_by_staff` | 409 | Staff paused this webhook endpoint, so enable, PATCH and rotate with an API key are refused and nothing changes. Only staff resume it. |
| `no_active_channel` | 409 | The workspace has no connected number, on a send or when registering a webhook. |
| `channel_not_available_for_contact` | 422 | (plan 32 / A7a) The resolved contact has no identity on the chosen channel (e.g. a WhatsApp-only contact addressed on a Messenger `channelId`). |
| `template_not_found` | 422 | No APPROVED template matches `name`/`id`. |
| `csw_window_closed` | 409 | WhatsApp's 24h window closed - send an approved template instead. Unchanged, WhatsApp-only meaning (plan 32 / A7a). In a workspace with per-number enforcement on (2026-11-18, §4.1), "closed" means closed on the number you send from. At payload version 2 (§3b) the body also carries `details: {channelId, windowExpiresAt, allowedSendTypes, reason}` for the refused channel (`reason` = `csw_window_closed`); `code` and `message` are the same at every version. |
| `messaging_window_closed` | 409 | (plan 32 / A7a) Messenger/Instagram's own re-engagement window closed - there is no template re-engagement for these two types through this API; a distinct code from `csw_window_closed`, never that one's meaning. At payload version 2 (§3b) the body also carries `details: {channelId, windowExpiresAt, allowedSendTypes, reason}`; `reason` is `automation_outside_window` when the contact is still inside the 7-day human-agent window (a human agent could reply from the inbox, an API key cannot), else `messaging_window_closed`. |
| `send_rejected` | 422 | WhatsApp/Meta rejected the send (message has the reason) - also covers a message `type` the chosen channel's type doesn't carry (e.g. `template` on Messenger/Instagram). |
| `lifecycle_move_not_allowed` | 409 | The contact PATCH's `lifecycle` value is a real stage, but there is no path there from the contact's CURRENT stage (e.g. it already won or lost) - `message` carries the reason. |
| `unsupported_type` | 400 | Unknown `type`. |
| `not_found` | 404 | Reaction target message not found / not in your workspace. On the `/workflows` routes: the workflow or run is not reachable by your key, for any reason (§6c). |
| `contact_not_found` | 404 | Contact not found / not in your workspace. Also on `POST /workflows/{id}/runs` (§6c); no contact is created. |
| `message_not_found` | 404 | Message id not on that contact's thread. |
| `node_not_allowed` | 422 | A workflow definition uses a node type a key may not use. `details` has `nodeId` and `nodeType`. On create, edit, publish, and in a validate issue (§6c). |
| `invalid_definition` | 422 | A workflow definition is not valid: wrong `schemaVersion`, a structure problem, or an id that is not in your workspace. `details` names `nodeId` and `field` where it applies. On create, edit, publish, and in a validate issue (§6c). |
| `workflow_not_runnable` | 409 | `POST /workflows/{id}/runs` on a workflow that cannot run now. `details.reason` is `unpublished`, `inactive` or `trigger` (not the contact shortcut). |
| `edit_conflict` | 409 | `PATCH /workflows/{id}` with an `expectedUpdatedAt` older than the workflow. Nothing is written; fetch it again and re-apply. |
| `idempotency_in_progress` | 409 | A duplicate `Idempotency-Key` is still processing (held at most 5 minutes). |
| `invalid_media_url` / `media_fetch_failed` / `oversize` / `unsupported_media` | 422 | Media fetch/validation failed (see §4.2). A fetch that takes longer than 60 s in total is `media_fetch_failed`, and so is a compressed response (the fetch asks for an uncompressed body). A response declaring a size over 100 MB is `oversize`, refused before its body is read. |
| `media_fetch_busy` | 429 | Too many media fetches are running at once: at most 4 in a server process and 2 per tenant. Nothing was sent; safe to retry shortly with the same `Idempotency-Key`. |
| `rate_limited` | 429 | The key is over its limits: more than 10 requests in progress or more than 600 started in a minute (§3a). The `Retry-After` header gives the seconds to wait before retrying. |
| `meta_rate_limited` | 429 | Meta is rate limiting the channel for a call made inside your request: a read receipt (`POST /contacts/{id}/read`) or a reaction send. Nothing was stored for the reaction. The `Retry-After` header gives the seconds to wait (Meta's value when it sent one, never more than 600). Distinct from `rate_limited`, which is this API's own per-key limit. |
| `busy_try_again` | 503 | This record is busy with another change, so the request waited too long. The request may or may not have been applied. Retry after the `Retry-After` header (seconds). For a send, always retry with the same `Idempotency-Key`: a send that was already stored is returned (`202`, `idempotencyReplay: true`), not sent again. Body message: "This record is busy with another change. Please try again in a moment." |

### Meta rate limits on a send

When Meta rate limits a WhatsApp send (HTTP 429, or error code `130429`, `131056`, `80007`, `4`, `17`, `32` or `613`) the message stays `pending` and the platform retries it itself: after 15, 60, 180 and 600 seconds, each plus up to 20% jitter, and later when Meta sends a `Retry-After` header (up to 600 seconds). That is at most 4 retries, about 14 minutes in all. The retry count is shared across causes: a Meta 5xx or network failure after rate limits uses the same count, so the total never exceeds the lower of the two budgets. No status event goes out while a retry is pending. If the retries run out the message ends `failed`, `status[].code` / `errorCode` keeps Meta's code (for example `130429`), and exactly one `failed` status event is sent. Code `131048` (spam rate limit) is never retried: the message ends `failed` on the first attempt. Other temporary failures (Meta 5xx, network) keep their own shorter retry schedule.

---

## 11. End-to-end quickstart


1. **Get credentials** from your Foundryx admin: an API key `fxw_live_…` and a webhook signing secret `whsec_…` (the admin registers your https callback URL and subscribes it to `message.inbound`, `message.status`, `message.reaction`).
2. **Stand up your webhook receiver** (§7) - verify signature, ack `2xx` fast, dedup on `id`, process async.
3. **Wait for an inbound message** (the user must message your WhatsApp number first to open the 24h window). You'll get a `message.inbound` webhook with `data.contact.id`.
4. **Reply free-form** within 24h:

   ```bash
   curl -X POST https://YOUR-FOUNDRYX-HOST/api/v1/omnichannel/messages \
     -H "Authorization: Bearer fxw_live_…" -H "Content-Type: application/json" \
     -d '{"to":"+60166753328","type":"text","text":{"body":"Thanks, on it!"}}'
   ```

   → `202 {"id":"…","status":"queued"}`. Watch for the `message.status` webhook.
5. **Outside 24h?** Check `cswExpiresAt` on the contact (§6a); if it's past or `null`, list templates (`GET /templates`) and send `type:"template"`.
6. **Pull history** any time: `GET /contacts/{contactId}/messages` → `{items, pagination}` of `MessageObject` (§9.1). Order on `timestamp`.
7. **Fetch media** from `message.url` - it's absolute and pre-signed, so it opens on a plain click (§8).


---

## 12. Embedding the conversation UI (iframe widget)

Instead of building your own chat UI (Option A), you can embed **our** conversation UI as a **chromeless, token-authed** `**<iframe>**` on any page of your app - e.g. the right-hand column of a CRM lead page. The iframe is the SAME inbox UI Foundryx runs internally (rich message types, media, templates, quick replies, live updates), with no app shell (no sidebar/header/login).

**Security model in one line:** the browser never holds the API key. Your **server** signs a short-lived **assertion** naming exactly one workspace + one contact (or the whole inbox) + a set of capabilities; Foundryx verifies it, mints a 15-minute access token scoped to that, and **re-checks the scope + caps on every API/WS call server-side** - the widget can never widen beyond what you signed. (Full rationale: §12.7.)

### 12.1 One-time setup - Foundryx side (operator)

Ask your Foundryx operator to create an **embed connection** for you on the workspace. It is a `connections` row with provider `**omnichannel_shared**` carrying two fields:

| Field | Meaning | Stored |
|----|----|----|
| `embedSecret` | the HMAC secret you sign assertions with (per connection) | **Fernet-encrypted, write-only** - set once, never echoed back |
| `allowedOrigins` | the exact parent origins allowed to embed + postMessage (e.g. `https://crm.acme.com`) | plain (drives `frame-ancestors` + the origin check) |

This is all done in the Foundryx dashboard at **Omnichannel ▸ Settings ▸ Embed access** (a shared-service login with `workspaces.manage` - e.g. your system admin):

* **Connection id** - copy it; it's the non-secret `?c=` / `iss` value (§12.2-12.3).
* **Embed secret** - click **Generate / Rotate**; the plaintext is shown **once** - copy it into your backend's secret store. Rotating instantly invalidates outstanding assertions.
* **Allowed origins** - add each parent origin permitted to embed (e.g. `https://crm.acme.com`).
* **Iframe snippet** - pick a workspace + thread/inbox and copy the ready-to-paste `<iframe>`.

That's it - no per-agent accounts on Foundryx; your *agents* never log in here (only the admin who configures this once). Your agents are federated via the assertion's `sub` (§12.2).

> **One embed connection = one consumer.** The `embedSecret` is per connection; a leak forges agents for that one connection only. Rotating `embedSecret` instantly invalidates every outstanding assertion.

### 12.2 The assertion (what your server mints)

A short-lived **JWT,** `**HS256**`**, signed with** `**embedSecret**` - minted **server-side only, never in the browser**.

| Claim | Type | Meaning |
|----|----|----|
| `iss` | string | the **connection id** from §12.1 |
| `aud` | string | `**"omnichannel-embed"**` (exact; anything else is rejected) |
| `sub` | string | your agent's stable user id - `(iss, sub)` is the federated identity Foundryx attributes replies to |
| `workspaceId` | string | the target workspace |
| `scope` | string | `**"inbox"**` (whole workspace) or `**"thread:<contactId>"**` (one thread) |
| `name` | string | agent display name (shown as "sent by") |
| `email` / `avatarUrl` | string? | optional agent profile |
| `caps` | string\[\] | subset of `["reply","assign","close","note","send_template"]`, or `["read_only"]` |
| `allowedOrigins` | string\[\] | your parent origins (mirrors the connection's `allowedOrigins`) |
| `iat` | number | issued-at (epoch seconds) |
| `exp` | number | `iat + 900` (15 min). **Required**: an assertion without `exp` is refused `401 invalid_assertion` ("Assertion must carry an exp claim."), and so is one whose `exp` is more than 15 minutes ahead (60 s clock-skew allowance): "Assertion exp must be at most 15 minutes ahead." |
| `jti` | string | unique id - **single-use**; mint a FRESH one for every handshake (see §12.4) |

`contactId` = the Foundryx contact id you already store per record (from the `message.inbound` webhook's `data.contact.id`, or a `GET /contacts` lookup). This is the only mapping you own: "this lead ↔ this Foundryx contact." Foundryx enforces the rest.

**Server-side mint (Node example):**

```js
import jwt from 'jsonwebtoken';
import { randomUUID } from 'crypto';

// Called by YOUR backend when the browser asks for an assertion (never in the browser).
function mintEmbedAssertion({ contactId, agent }) {
  const now = Math.floor(Date.now() / 1000);
  return jwt.sign({
    iss: process.env.FX_EMBED_CONNECTION_ID,      // the connection id
    aud: 'omnichannel-embed',
    sub: agent.id,
    workspaceId: process.env.FX_WORKSPACE_ID,
    scope: `thread:${contactId}`,                 // or 'inbox'
    name: agent.name,
    email: agent.email,
    caps: agent.canReply ? ['reply','send_template','note'] : ['read_only'],
    allowedOrigins: ['https://crm.acme.com'],
    iat: now,
    exp: now + 900,
    jti: randomUUID(),
  }, process.env.FX_EMBED_SECRET, { algorithm: 'HS256' });
}
```

Expose it as an endpoint on **your** app (e.g. `GET /internal/fx-embed-assertion?leadId=…`) that maps the lead → contactId, checks the agent's own RBAC to decide `caps`, and returns `{ assertion }`. **Never ship** `**embedSecret**` **to the browser.**

### 12.3 Mount the iframe

```html
<iframe
  src="https://YOUR-FOUNDRYX-HOST/embed/omnichannel/thread?c=<connectionId>"
  style="width:100%; height:100%; border:0;"
  allow="clipboard-write">
</iframe>
```

* `?c=<connectionId>` - the **non-secret connection id** (= `iss`). It drives the `frame-ancestors` CSP (§12.7). The **assertion is NEVER in the URL** - it arrives via postMessage.
* **Sizing (your box, our fill):** the widget fills 100% of the iframe and reflows with no horizontal scroll down to \~375px. The message list **scrolls internally** and the composer pins to the bottom, so a long thread never stretches the iframe - just give the `<iframe>` an explicit height (your column's height, or `100vh`).
* **Routes:** `/embed/omnichannel/thread` (scope `thread:<contactId>`, messages-only side-panel by default) · `/embed/omnichannel/inbox` (scope `inbox`, full workspace inbox - this one also posts `resize {height}` so you can auto-size it).

### 12.4 The postMessage handshake

Envelope for every message: `{ v: 1, type, payload }`. **Validate** `**event.origin**` **on every message** (accept only the Foundryx embed origin) - never `*`.

```js
const FX_ORIGIN = 'https://YOUR-FOUNDRYX-HOST';
const iframe = document.getElementById('fx');

window.addEventListener('message', async (e) => {
  if (e.origin !== FX_ORIGIN) return;                 // trust only the widget origin
  const msg = e.data;
  if (!msg || msg.v !== 1) return;

  if (msg.type === 'ready' || msg.type === 'needToken') {
    // Mint a FRESH assertion from YOUR server for EACH ready/needToken (single-use).
    const { assertion } = await fetch(`/internal/fx-embed-assertion?leadId=${leadId}`).then(r => r.json());
    iframe.contentWindow.postMessage(
      { v: 1, type: msg.type === 'ready' ? 'init' : 'token',
        payload: { assertion, theme: { primary: '#7c3aed' }, colorScheme: 'light' } },
      FX_ORIGIN,                                       // origin-pinned, never '*'
    );
  }
  if (msg.type === 'activity') { /* {kind, contactId} - refresh "last contacted", NO content */ }
  if (msg.type === 'resize')   { /* {height} - inbox mode: size the iframe */ }
});
```

Message types:

| Direction | type | payload | when |
|----|----|----|----|
| widget → you | `ready` | `{}` | mounted; asking for `init` |
| widget → you | `needToken` | `{}` | token near expiry; mint a fresh assertion |
| widget → you | `resize` | `{ height }` | content height changed (inbox mode) |
| widget → you | `activity` | `{ kind, contactId }` | coarse "message sent/received/assigned" - refresh your record's last-contacted. **No message content crosses the boundary.** |
| you → widget | `init` | `{ assertion, theme, colorScheme }` | reply to `ready` - starts the session + first paint |
| you → widget | `token` | `{ assertion }` | reply to `needToken` - silent refresh |
| you → widget | `theme` | `{ theme, colorScheme }` | live re-skin (dark toggle / rebrand) |

> **MUST - one fresh assertion per handshake.** Assertions are single-use (`jti`). Mint a new one for **every** `ready` and **every** `needToken`; never cache/reuse. Reusing one → `401 replayed` on the second use. (The widget minimises re-`ready`, but correctness rests on you minting fresh.)

`theme` = whitelisted brand primitives (`{ primary, surface, text, bubbleIn, bubbleOut, radius, … }`); `colorScheme` = `"light" | "dark"`.

While your tenant is suspended or archived, new embed sessions and requests are refused (`403`). A socket that is already open keeps running until it reconnects. Everything works again once the tenant is restored.

### 12.5 Scopes - the widget only ever sees what you signed

* `**thread:<contactId>**` - the widget can read/act on **only that contact**. Any attempt (via the UI or a hand-crafted API call with the token) to read another contact's thread, or to list the workspace, returns `**403**`. The live WebSocket is filtered server-side too - it only receives that contact's events.
* `**inbox**` - the token can list + open every thread in the workspace.
* **Cross-workspace is impossible:** the token is bound to one `workspaceId`; a query for another workspace's data is refused. A token minted by connection A can never touch connection B's data.

### 12.6 Capabilities - writes are enforced server-side

Put the agent's real permissions in `caps`. Foundryx rejects (`403`) any write whose cap is absent, **regardless of what the widget shows** (hiding a button is UX only):

| cap | unlocks |
|----|----|
| `reply` | send free-form / media / interactive / location / contacts |
| `send_template` | send an approved template (outside the 24h window) |
| `assign` | assign / reassign the thread |
| `close` | snooze / close / reopen |
| `note` | add an internal note |
| `read_only` | read only - every write `403`s |

### 12.7 Security recap (all enforced by Foundryx, not the widget)


1. **Replay** - `jti` single-use, 15-min assertion TTL.
2. **Scope** - thread-scoped tokens cannot widen (server-checked every request, incl. WS).
3. **Caps** - every write cap re-checked server-side.
4. **Blast radius = one connection** - `embedSecret` per connection, rotatable.
5. **Clickjacking** - the embed page emits `Content-Security-Policy: frame-ancestors <your allowedOrigins>` (resolved from `?c=<connectionId>`), so no other site can frame it. Absent/unknown `?c=` → `frame-ancestors 'none'`.
6. **postMessage** - origin-validated both directions; never `*`.
7. **Throttled** - `/embed/session` rides the platform IP throttle.

### 12.8 Endpoints (embed)

| Method | Path | Auth | Purpose |
|----|----|----|----|
| GET | `/embed/omnichannel/thread?c=<connectionId>` | none (boots bare) | chromeless single-thread widget page |
| GET | `/embed/omnichannel/inbox?c=<connectionId>` | none (boots bare) | chromeless full-inbox widget page |
| POST | `/embed/session` | the assertion IS the credential | widget exchanges assertion → access token (called by the widget, not you) |
| GET | `/embed/frame-policy?c=<connectionId>` | none | `frame-ancestors` source (used by the platform middleware) |

Everything else (conversation reads/sends, templates, quick-replies, members, WebSocket) is the **same** omnichannel API the internal inbox uses - the widget calls it with the embed access token as `Authorization: Bearer …`; you don't call those directly in Option B.

### 12.9 Troubleshooting

| Symptom | Cause / fix |
|----|----|
| Widget spins forever | It never got `init`. Your parent must reply to `ready` with `init { assertion }`. Opening the embed URL directly (no parent) always spins - by design. |
| `401 invalid_assertion` | Bad signature (wrong `embedSecret`), wrong `aud`, malformed JWT, or unknown `iss`. |
| `401 invalid_assertion` "Assertion must carry an exp claim." | The assertion has no `exp` claim. Add `exp` (`iat + 900`); an assertion without it would never expire, so it is refused. |
| `401 invalid_assertion` "Assertion exp must be at most 15 minutes ahead." | The assertion lives longer than 15 minutes. Mint a fresh one per session with `exp = iat + 900` or less. |
| `401 replayed` | You reused an assertion. Mint a fresh one per `ready`/`needToken` (§12.4). |
| `401 expired` | Assertion older than 15 min, or clocks skewed >60s. |
| `403 tenant_suspended` | Your tenant is suspended or archived. |
| `403 origin_not_allowed` | The parent origin you're embedding from isn't in the connection's `allowedOrigins`. |
| Browser refuses to frame it ("refused to display / frame-ancestors") | Your origin isn't in `allowedOrigins`, or you didn't pass `?c=<connectionId>`. |
| `403` on a reply/assign | The token's `caps` don't include that action (or it's `read_only`). |
| Empty / wrong thread | Wrong `contactId` in the `scope`, or wrong `workspaceId`. |


---

## 12a. The web chat widget (your website's visitors)

§12 embeds YOUR AGENTS' inbox in your app. This section is the opposite direction: a **chat bubble on your public website**, so your customers can start a conversation that lands in the same Foundryx inbox as WhatsApp, Messenger and Instagram. Two different features, two different secrets - do not mix them up.

|  | §12 embed (agent-facing) | §12a web chat (visitor-facing) |
|----|----|----|
| Who uses it | Your logged-in agents | Anonymous visitors on your website |
| Configured as | An `omnichannel_shared` **connection** (operator-created) | A **WEBCHAT channel** in the Foundryx dashboard |
| Secret | `embedSecret` (per connection) | **`widgetSecret`** (per channel; shown once at connect and once per rotation) |
| What it signs | A JWT assertion (`timestamp . rawBody`) | A host identity assertion, `hex(HMAC-SHA256(key = widgetSecret, msg = userRef))` |
| Endpoint your code calls | `POST /embed/session` | none - the loader script calls `POST /public/omnichannel/webchat/{widgetKey}/session` for you |

### 12a.1 One-time setup - Foundryx side

1. In the dashboard: **Omnichannel > Settings > Channels > Connect > Web chat**. You get a **widget key** (public - it lives in your page source) and a **widget secret** (shown once; store it on your server).
2. Add every exact origin the widget may run on to the channel's **Allowed origins** (e.g. `https://shop.acme.com`). Exact origins only - no wildcards, no path, no trailing slash.
3. Set appearance, greeting, offline greeting and the pre-chat toggles in the **Widget** tab, and copy the install snippet from the same tab.

### 12a.2 Mount the widget

Paste the snippet into every page that should carry the bubble, ideally just before `</body>`:

```html
<script src="https://YOUR-FOUNDRYX-HOST/omnichannel/widget/wk_XXXXXXXXXXXX.js" async></script>
```

That is the whole integration for an anonymous widget. The script mounts an iframe, starts a visitor session **from your page** (which is how the allowed-origin check sees your real origin), keeps the visitor's token in **your** page's `localStorage` under `fx-webchat-token:<widgetKey>`, and injects no stylesheet into your page.

If the origin is not on the allowlist, or the channel is inactive, the script renders **nothing** - no bubble, no error, no console noise. Check the allowed origins first.

### 12a.3 Identify a signed-in customer (optional)

By default every visitor is anonymous and one browser is one conversation. If your site knows who the visitor is you can say so - but only your SERVER may vouch for that, never the browser. Mint the assertion server-side:

```
hash = hex(HMAC-SHA256(key = widgetSecret, msg = userRef))
```

`userRef` is your own stable id for that customer (letters, digits, `-`, `_`, `.`, `:`, `@`; 128 characters max). Node:

```js
const crypto = require('crypto');
const hash = crypto.createHmac('sha256', WIDGET_SECRET).update(userRef).digest('hex');
```

Hand `{ userRef, hash }` to the widget either before the script loads:

```html
<script>
  window.fxChatIdentity = { userRef: "cust_8421", hash: "9f2c..." };
</script>
<script src="https://YOUR-FOUNDRYX-HOST/omnichannel/widget/wk_XXXXXXXXXXXX.js" async></script>
```

or at any time afterwards (e.g. once your own login completes):

```js
window.fxWebchat.identify({ userRef: "cust_8421", hash: "9f2c..." });
```

A verified assertion binds the conversation to the identity `host:<userRef>`, so the same customer keeps ONE thread across devices and browsers. A missing, malformed or non-verifying assertion is **silently ignored** and the session continues anonymously - there is no error callback and no visible difference, so verify the recipe with a test value before you ship. Rotating the widget secret invalidates every previously minted assertion at once.

### 12a.4 Reading and replying through this API

A web chat contact behaves like any other contact:

- `channelType` reads `WEBCHAT` on every contact and message shape (§9).
- Address it with `"to": "webchat:<value>"` (§4.1), where `<value>` is the identity's stored form - `visitor:<visitorId>` or `host:<userRef>`. Like `psid:`/`igsid:` it resolves an EXISTING identity on the chosen channel and never creates one.
- There is **no messaging window**: `cswExpiresAt`, `windowExpiresAt` and `humanAgentExpiresAt` all read `null`, and a send is never refused for window reasons.
- `visitorLastSeenAt` is a presence fact (the visitor's last session start / message / socket connect), not an authorization fact.
- `visitorProfile` carries the `{name?, email?, phone?}` the visitor typed into the **pre-chat form**. Treat it as **unverified, self-declared input**: anyone can type anything into a public chat box, so it is deliberately kept OUT of the contact's own `phone`/`email` (which are matching keys) and is never used to look a contact up. If you verify one of those values by your own means, promote it yourself with `PATCH /contacts/{identifier}`.

### 12a.5 What a visitor can and cannot do

| | |
|----|----|
| Send text | Yes, up to 4096 characters |
| Receive text and agent media (image / video / audio / voice / document) | Yes - media arrives as a short-lived signed URL |
| Upload a file | **No** - this version has no visitor upload endpoint at all |
| See agent names / emails / internal notes / tags / lifecycle / close reasons | **No** - the visitor surface emits a fixed, allowlisted field set plus the display name configured on the channel |

---

## 13. Developer Logs Console - troubleshooting your integration

Both integration paths (the API in §2-§11 and the embed in §12) used to be fire-and-forget: if a send didn't arrive or an embed token was rejected, there was nowhere to look. The **Developers ▸ Logs** console fixes that - it's a single, source-tagged activity feed of **everything your integration does**, with **trace-id correlation** so one consumption is visible end-to-end.

> **Where it lives.** In the Foundryx **dashboard** (session login), under **Developers ▸ Logs**. It is **not** a consumer API - your engineer views it in the UI. Access needs a shared-service login with the `integration_logs.read` permission (your system admin, or ask your Foundryx operator to open it for you). Data is **tenant-scoped** - you see only your own tenant's activity.

### 13.1 What gets logged (four sources, one feed)

| Source | Captures | Example `operation` |
|----|----|----|
| `**inbound_api**` | Every call you make to `/api/v1/omnichannel/*` (§2-§11) - latency + status, incl. failures | `POST /messages`, `GET /contacts` |
| `**outbound_meta**` | Foundryx's resulting call to the Meta/WhatsApp Graph API (send, template submit, sync) | `graph:send` |
| `**webhook_delivery**` | Each attempt to POST an event to **your** callback URL (§7) - merged in from the per-channel delivery log | `webhook:message.status` |
| `**embed_session**` | Each embed assertion → access-token exchange (§12) - success or the typed rejection | `embed:session` |

Each row carries: **source**, **operation**, **status** (`success` / `error` / `pending`), the **HTTP / Meta status code**, an **error code** (e.g. `csw_window_closed`, `invalid_api_key`, `expired`), **latency (ms)**, the **workspace**, which **API key** made the call, an **external ref** (the Meta `wamid` or webhook event id), and the **timestamp**.

### 13.2 Trace correlation - one consumption, end-to-end

The console mints a **trace id** on each inbound gateway call and threads it through the work that call triggers. So a single "send a message" fans out to correlated legs:

```
trace 7f3c…  ┌─ inbound_api      POST /messages            202  18ms
             ├─ outbound_meta    graph:send                200  240ms   wamid=wamid.HBg…
             └─ webhook_delivery  webhook:message.status    200  95ms    (DELIVERED → your URL)
```

Open any row → the **trace timeline** shows every leg with its status and latency. The async `message.status` delivery (which only knows the `wamid`) is joined back to the originating trace by that external ref - so you can follow **your API call → the Meta send → the delivery receipt back to you** in one view. This is the fastest way to answer "where did my message stop?":

* error on the `**inbound_api**` leg → your request was rejected (bad body, closed 24h window, unknown template) - the `error_code` says which (cross-ref §10).
* `inbound_api` OK but `**outbound_meta**` errored → Meta rejected the send (the leg carries the Graph status + reason).
* both OK but the `**webhook_delivery**` leg is failing/retrying → your callback URL is down or slow (see the response code + §7 retry/auto-disable rules).

### 13.3 Redaction & retention

* **Redaction.** Request/response bodies are stored **redacted** - any `Authorization`, API key, token, secret, `assertion`, `embedSecret`, or password field is masked to `***`. WhatsApp **message text is preserved** (it's content, not a credential), so you can still see what was sent.
* **Large or unreadable bodies.** A body over the capture limit, or JSON that does not parse, is shown as a note with its size (for example `json body (N bytes) not captured`), never as raw text. This applies to every route, including the API key routes.
* **Retention.** Rows are pruned per tenant - default **30 days**. An admin with `integration_logs.manage` can change the window in **Developers ▸ Logs ▸ Settings**.

### 13.4 Finding things

Filter by **source**, **status**, **time**, or **workspace**; search by request **path**, **trace id**, or **external ref** (paste a `wamid` or a webhook event id to jump straight to the consumption it belongs to). The console is generic and core - as Foundryx adds more consumable services, they log to this **same** feed.

> This complements, and now unifies, the older per-channel **webhook Deliveries** dialog (§7) - webhook attempts appear here too, correlated to the send that caused them.


---

## Appendix - quick endpoint index

**Consumer Gateway (API key):**

| Method | Path | Purpose | Returns |
|----|----|----|----|
| POST | `/api/v1/omnichannel/messages` | Send a message (all types) | `202 {id, status, idempotencyReplay}` |
| GET | `/api/v1/omnichannel/channels` | List the workspace's channels (`isDefault` marks the implicit send channel, none when `channelId` is required) | `{data[]}` of channel items (§5a) |
| GET | `/api/v1/omnichannel/templates` | List approved templates | `{data[]}` |
| GET | `/api/v1/omnichannel/contacts` | List contacts (filters incl. `updatedSince`, `channelId` + paging) | `{data[], total, page, pageSize}` of `ThreadItem` |
| GET | `/api/v1/omnichannel/contacts/{identifier}` | Get a contact | `ThreadItem` |
| PATCH | `/api/v1/omnichannel/contacts/{identifier}` | Update contact (name/priority/assignee/team/language/countryCode/customFields/tags/lifecycle) | `ThreadItem` |
| GET | `/api/v1/omnichannel/contacts/{identifier}/messages` | Message history | `{contactId, data[], nextBefore}` of `MessageItem` |
| GET | `/api/v1/omnichannel/contacts/{identifier}/messages/{messageId}` | Get one message | `MessageItem` |
| POST | `/api/v1/omnichannel/contacts/{identifier}/conversation/open` | Open conversation | `ThreadItem` |
| POST | `/api/v1/omnichannel/contacts/{identifier}/conversation/close` | Close conversation | `ThreadItem` |
| POST | `/api/v1/omnichannel/contacts/{identifier}/comments` | Add internal note | `201` `MessageItem` |
| POST | `/api/v1/omnichannel/contacts/{identifier}/read` | Mark read (unread to 0, WhatsApp read receipt per channel) | `{contactId, receipts[]}` |
| GET | `/api/v1/omnichannel/webhooks` | List your webhook endpoints | `{data[]}` |
| POST | `/api/v1/omnichannel/webhooks` | Register one for all channels, `channelId` null (secret shown once; `409 no_active_channel` with no active channel) | `201 {endpoint, signingSecret}` |
| PATCH | `/api/v1/omnichannel/webhooks/{id}` | Update name/url/events | `WebhookEndpoint` |
| POST | `/api/v1/omnichannel/webhooks/{id}/rotate` | New signing secret | `{signingSecret}` |
| POST | `/api/v1/omnichannel/webhooks/{id}/enable` \| `/disable` | Pause / resume (`409 endpoint_paused_by_staff` on enable when staff paused it) | `WebhookEndpoint` |
| DELETE | `/api/v1/omnichannel/webhooks/{id}` | Remove | `204` |
| GET | `/api/v1/omnichannel/webhooks/{id}/deliveries` | Delivery history (`status`, `limit`, `before`) | `{data[], nextBefore}` |
| GET | `/api/v1/omnichannel/workflows/catalog` | Node types a key may use, plus the workspace's pickers | `{nodes[], options}` (§6c) |
| POST | `/api/v1/omnichannel/workflows` | Create a workflow | `201` workflow |
| GET | `/api/v1/omnichannel/workflows` | List the workspace's workflows (paged) | `{data[], nextCursor}` |
| GET | `/api/v1/omnichannel/workflows/{id}` | Get a workflow | workflow |
| PATCH | `/api/v1/omnichannel/workflows/{id}` | Edit (`expectedUpdatedAt` -> `409 edit_conflict`) | workflow |
| DELETE | `/api/v1/omnichannel/workflows/{id}` | Archive | `204` |
| POST | `/api/v1/omnichannel/workflows/validate` | Check a definition, saves nothing | `{valid, issues[]}` |
| POST | `/api/v1/omnichannel/workflows/secrets` | Store a secret header value (write-only) | `201 {secretId, host}` |
| PUT | `/api/v1/omnichannel/workflows/secrets/{secretId}` | Replace it | `{secretId, host}` |
| POST | `/api/v1/omnichannel/workflows/files` | Store a file for a Send message step (multipart `file`) | `201 {fileId, name, mimeType, sizeBytes, kind}` |
| POST | `/api/v1/omnichannel/workflows/{id}/publish` \| `/unpublish` | Publish the draft / take it down | workflow |
| PUT | `/api/v1/omnichannel/workflows/{id}/active` | Turn on or off (`{isActive}`) | workflow |
| GET | `/api/v1/omnichannel/workflows/{id}/versions` | Published versions (paged) | `{data[], nextCursor}` |
| GET | `/api/v1/omnichannel/workflows/{id}/runs` | Runs of a workflow (paged) | `{data[], nextCursor}` |
| GET | `/api/v1/omnichannel/workflows/runs` | Every run of every owned workflow (paged, filters `workflow_id`, `status`, `from`, `to`) | `{data[], nextCursor}` |
| GET \| PUT | `/api/v1/omnichannel/workflows/settings` | Run retention days for the workspace (`{runRetentionDays}`, 1 to 3650) | `{runRetentionDays, isDefault}` |
| GET | `/api/v1/omnichannel/workflows/runs/{runId}` | One run with its nodes | run + `nodes[]` |
| POST | `/api/v1/omnichannel/workflows/{id}/runs` | Run the published workflow for one contact (`{contact, inputs?}`) | `202` run |
| GET | `/api/v1/omnichannel/business-hours` | The workspace's hours and their `source` | `{workspaceId, timezone, windows, source}` |
| PUT | `/api/v1/omnichannel/business-hours` | Set the workspace's own hours | same shape, `source` `workspace` |
| GET | `/omnichannel/media/{messageId}` | Fetch media bytes | binary |

The **contact and message** read endpoints above also accept `?format=rio` for the respond.io shape (§6b). `/templates` and the send/webhook routes have a single shape.

`{identifier}` = `phone:+60…` | `id:<uuid>` | bare `<uuid>`.

**Managed for you in the Foundryx dashboard (session-authed):** workspace + channel onboarding (Embedded Signup), API-key mint/revoke, template authoring/submission, and the per-attempt webhook delivery log. (Webhook registration itself is now self-serve - see §7.)

**Troubleshooting in the Foundryx dashboard (session-authed,** `**integration_logs.read**`**):** **Developers ▸ Logs** - one trace-correlated activity feed across inbound API calls, outbound Meta calls, webhook deliveries, and embed sessions; redacted bodies; per-tenant retention (default 30 days). See §13.

**Webhooks (Foundryx → your https URL):** `message.inbound`, `message.outbound`, `message.status`, `message.reaction`, `contact.updated` - signed with `X-Fx-Signature`.

**Web chat widget on your public site (§12a) - identity assertion signed with** `**widgetSecret**`**:** paste one `<script src=".../omnichannel/widget/<widgetKey>.js">` tag; the loader calls `POST /public/omnichannel/webchat/{widgetKey}/session` for you. Nothing else to build.

**Embed the UI (Option B, §12) - assertion signed with** `**embedSecret**`**:**

| Method | Path | Purpose |
|----|----|----|
| GET | `/embed/omnichannel/thread?c=<connectionId>` | chromeless single-thread widget |
| GET | `/embed/omnichannel/inbox?c=<connectionId>` | chromeless full-inbox widget |
| POST | `/embed/session` | widget exchanges assertion → 15-min access token (widget-called) |
| GET | `/embed/frame-policy?c=<connectionId>` | `frame-ancestors` origin source |

**Managed for you in the Foundryx dashboard (session-authed) for embedding:** the operator creates the `**omnichannel_shared**` **connection** carrying your `embedSecret` (write-only) + `allowedOrigins`, and gives you the **connection id**. You mint assertions server-side (§12.2) and run the postMessage handshake (§12.4).