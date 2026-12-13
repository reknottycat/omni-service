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

On a clean probe, `authorization_required` means the unconfigured client reached the expected initial state and confirmed close. It does **not** mean ready to scan: approval must still be bound to a new persistent profile, a verified intended owner and test peer, and the separate operator handoff below. `probe_failed` means the binary, process or clean close could not be verified; it triggers no retry or account access.

### Prepare an empty profile (DGX/Linux, no credentials)

From the candidate installation, point the command at an existing, operator-only
0700 parent that is **not** part of the production install or a Telegram profile:

```sh
python -m omni_service.telegram_native_profile --parent /absolute/private/test-root \
  --test-label trial-01 --confirm-empty-test-profile
```

The receipt must show `empty_profile_prepared` and `authorization_started: false`.
Only a new 0700 directory is created. Existing destinations are refused, including
an existing empty directory; the command does not examine their contents. Parent
resolution rejects symbolic links and unsafe ownership/modes. This does not
provision an account or store a key, open the signup session, start Telegram, or
touch the bridge. No QR link is generated by this command.

Before a real handoff, bind an explicitly approved test account, private peer and
Feishu room to the new profile. In a dedicated worker, require the initial TDLib
state, pin the profile for that worker's lifetime, then verify reachability and
request the official QR only on the allowed transition from
`authorizationStateWaitPhoneNumber`. Show the transient link locally to the
intended account holder only after TDLib reports
`authorizationStateWaitOtherDeviceConfirmation`; do not save the link, code,
password or challenge in logs or relay messages. A later `authorizationStateReady`
must be followed by exact `getMe` identity verification before any chat operation.
Additional authentication states, mismatched identity and dropped authorization
are not success; no send or automatic retry. A restart/read-only reattachment and
a single consented old-chat delivery with a real Feishu receipt remain separate
acceptance steps.

Official TDLib contracts: [request QR authentication](https://core.telegram.org/tdlib/docs/classtd_1_1td__api_1_1request_qr_code_authentication.html),
[waiting for confirmation from another device](https://core.telegram.org/tdlib/docs/classtd_1_1td__api_1_1authorization_state_wait_other_device_confirmation.html).

### Reopen-only worker primitive (offline contract)

`telegram_native_session.open_authorized_session` is default-off and is not
itself a bridge entry point. The dedicated account worker uses it to
reopen a separately authorized test profile with its existing key. The path
checks, exclusive lock, library pin, regular account identity, and exact
already-known private chat must all pass before the send-only object is returned.
An unconfigured login state fails without requesting a code or QR. The account
worker must terminate after a failed close; it must not retry or share the
receiver. This module does not process Feishu identity, implement the worker
socket protocol, or enable live startup.

The tests use a TDLib substitute and a private temporary local directory.
They do not establish that SQLite session reuse, Telegram login, real network
delivery, or the configured Feishu roster works on DGX.

### Startup connection (disabled unless explicitly configured)

The existing `personal_runner run` accepts optional `telegram_native_staff`.
Missing section or `enabled: false` starts no worker. A test-only enabled
section references the exact `room_id`, `staff_id`, and `peer_id` from the
existing setup; `library` (absolute pinned TDLib path), `sha256` and `profile`
(absolute dedicated already-authorized test session); plus the names of three
operator-supplied environment variables `api_id_env`, `api_hash_env`, and
`database_key_env` (32-byte key encoded in hex). Never put values in the
configuration or logs. Do not reuse the temporary onboarding session or a
production user profile.

The worker inherits one anonymous Unix socket (no public listener or general
TDLib RPC). It handles only text to the peer checked at startup, and releases
the session when the parent closes. The parent uses the existing durable send
claim, exact conversation and staff checks and Feishu callback. Loss of the
worker or a missing acknowledgement makes the in-flight delivery unknown
and is not automatically retried. The official Business Bot authorization
and normal reply rules are unchanged.

Offline tests exercise the runner's composition, disabled state, real child
refusing a missing profile, scoped text socket with a fake transport,
clean shutdown, malformed/overridden targets and a lost acknowledgement.
After independent approval, real acceptance still requires the designated DGX
test profiles and exactly one authorized plain-text send from the bound Feishu
test room to the verified Telegram private peer after more than 24 hours,
with one matching receipt and no duplicate. This change does not authorize
login, binding changes, live testing or deployment.

### Isolated QR operator handoff

The operator is disabled by default. Work from the reviewed checkout on DGX with a
private, foreground Linux terminal that is not recorded or shared. Verify the pinned
TDLib binary and optional local QR encoder in that environment, and prepare a new
empty profile as above. Before any live action, have the owner and operator confirm one
Telegram test account, one different private test peer, the Feishu test app and room,
and the authorized staff identity. A private regular 0600 scope JSON must contain
exactly `purpose: "isolated-telegram-qr-test"`, Unix integer `expires_at` no more than
30 minutes ahead, and `owner_id`, `peer_id`, `app_id`, `room_id`, `staff_id`.
The Feishu fields record the approved scope; the QR step does not verify its roster.

Use the following command first without the enable flag. Expected output is
`disabled` with exit 2. In an isolated rehearsal, use synthetic IDs and a nonexistent
application-file path, add the enable flag, and deliberately decline at the hidden
confirmation prompt. Expect `test_qr_not_confirmed` with exit 2, no key prompt, no
QR and a still-empty profile. Rehearsal does not require credentials or network login.

```sh
python -m omni_service.telegram_native_qr_operator \\
  --scope-file /private/test/scope.json --profile /private/test/telegram-native-test-trial-01 \\
  --library /absolute/path/libtdjson.so --sha256 VERIFIED_BINARY_SHA256 \\
  --application-file /private/test/telegram-app.json
```

Only after separately scoped owner approval, add `--enable-isolated-test-qr` and type
`AUTHORIZE TEST ACCOUNT ONLY` in the private terminal. Enter the dedicated 64-hex profile
key only at the hidden prompt. Do not copy the QR, application credentials or key into
chat, logs or command arguments. Stop on expiry, unexpected state, wrong identity or
uncertain result; a local failure does not revoke a remote device automatically. The
owner can revoke the exact test device in Telegram before a fresh attempt. A verified
owner is not a delivery receipt: reopening and the separately approved single >24-hour
Feishu-to-Telegram send with one receipt and no restart replay are later checks.
