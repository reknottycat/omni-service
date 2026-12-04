# Native Telegram staff route: staging and acceptance

This path is default-off. The Telegram Business Bot onboarding and inbound service do not use this path. No Telegram banner preference, bot binding, welcome message or AI route is changed.

## Process and authorization boundary

Use one native TDLib client in a dedicated worker process, never the temporary bot-setup session. Pin the installed TDLib binary/version. The bridge must use an authenticated local endpoint (owner-controlled Unix socket, no external listener) and configure one account and explicit staff, room and existing private peer tuples. The receiver must be exclusive from initialization through a confirmed close. No RPC passthrough, account discovery, contact enumeration, chat history, logged chat updates, bulk sends or ordinary Feishu fallback. Deliver unrelated updates to the in-order native event sink; that sink must not persist message content or call TDLib recursively. Only one reviewed human text at a time, using the existing durable outbox. Telegram's native message ID is not a Bot API recall ID.

The persistent profile is a later deployment prerequisite, not part of this patch. Create a **new** operator-approved profile directory owned by the service account (0700, no symlinks), with a new database key managed by the host secret store. Do not copy, import or inspect another app's session. Keep API credentials and the database key out of repo settings, argv, logs, and receipts. The owner authorizes the new device; the worker closes cleanly without automatic logout, and an owner can revoke that exact device through Telegram. Missing identity, revoked room/peer capability and untrusted content must be handled without changing the existing Bot route. An error touching the receiver ownership or update sink makes sent status unknown if submission has already begun; do not respawn a failed request or auto-send the same text.

## No-send checks before enabling

1. In a clean DGX process load and verify the pin, observe an unconfigured session, reject a second receiver and close cleanly. This local check proves nothing about the TCP path.
2. After explicit approval in a disposable session, verify native network reachability and owner identity and the selected existing private peer (read-only; no test content, no Bot API substitution). Confirm readiness again after a normal close and restart. Check that the Feishu private room and actual staff roster still match the selected tuple.
3. Only after an approved test peer/room is identified, send one non-sensitive test phrase after more than 24 hours without inbound. Verify actual Telegram delivery to that peer, an exact outgoing terminal and one status in the original Feishu room; no duplicate owner echo or automatic reply. Separately verify genuine Russian inbound→Chinese and approved Chinese outbound→Russian. The legacy Bot response window and binding should be unchanged.
4. Simulate loss after upstream accepts but before SQLite records the result; restart must read or report unknown and never submit again. Separately test revocation and wrong peer, wrong identity, unrelated updates and a concurrent second sender. Do not record live user content as evidence.

The connected Business Bot bar is a Telegram client feature. Neither this route nor pausing its worker hides it. Do not modify the upstream binding merely to remove a banner without a separate acceptance plan.

References: [TDLib modern JSON receiver contract](https://core.telegram.org/tdlib/docs/td__json__client_8h.html), [Telegram Business Bot action bar](https://core.telegram.org/api/action-bar#manage-a-connected-business-bot).

### Local readiness check (no login or send)

Use `telegram_native_preflight.readiness(enabled=True, scope=StaffScope(...), library=..., sha256=...)` on Linux with a locally reviewed scope and pinned TDLib binary. Without enabling it, the helper returns `disabled` without opening a socket or starting a process. Without an exact account/peer/app/room/staff tuple it returns `scope_required`. The fresh process accepts only a framed, scope-bound `preflight` request over its inherited anonymous Unix socket. No profile, credentials, message, raw RPC, or external listener are accepted. It does not receive the identifiers themselves.

On a clean probe, `authorization_required` means the unconfigured client reached the expected initial state and confirmed close. It does **not** mean ready to scan: approval must still be bound to a new persistent profile, a verified intended owner and test peer, and a separately implemented authorization handoff. `probe_failed` means the binary, process or clean close could not be verified; it triggers no retry or account access.
