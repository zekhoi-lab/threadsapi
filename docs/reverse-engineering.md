# Reverse engineering notes: Threads sessions, app identity, request shapes

How the `threads_api.web` and `threads_api.mobile` clients were worked out (November 2026), and how to refresh them when Meta changes something. Private endpoints are against Meta's terms: use test accounts only.

## 1. Sessions are client-specific

The same Instagram account gets a different session depending on the client that logs in, and Threads only accepts some of them. Tested with real accounts:

| Session made by → used on | threads.com web | Instagram mobile API | Threads mobile API |
| --- | --- | --- | --- |
| Browser login on threads.com (cookies `sessionid`, `ds_user_id`, `csrftoken`, `mid`, `ig_did`, `rur`) | ✅ | ✅ (`login_by_sessionid` → `accounts/current_user`) | ❌ `feedback_required` |
| instagrapi login with the **Instagram** app identity | ❌ 404 | ✅ | ❌ `login_required` (Threads app id) / "only supports text_app" (Instagram app id) |
| instagrapi login with the **Threads** app identity | not tested | not tested | ✅ reads, like, reply, repost, follow |

Consequences:
- `ThreadsWebClient` needs browser cookies.
- `ThreadsMobileClient` needs its own login with the Threads app identity.
- The old `ThreadsAPI` trick (reusing an Instagram app token for Threads) no longer works.

## 2. Threads app identity: where it comes from

`threads_api/mobile/client.py` holds `THREADS_APP` (version, version code, bloks versioning id) and `THREADS_APP_ID`. The bloks versioning id and the version code belong to one app build; a wrong pair makes a step inside the login flow answer 404.

### Refresh runbook

1. **Get the APK by hand.** Download the latest Threads (`com.instagram.barcelona`) APK from APKMirror or a similar mirror in a browser. Automated downloads are blocked by Cloudflare, and getting around that is not something to script. A plain APK is easiest; for a split bundle (APKM/XAPK), use the base APK inside it.
2. **Extract the identity offline.** The script only reads the zip; it never installs or runs the APK:

   ```bash
   pip install androguard
   python scripts/threads_app_identity.py threads-<version>.apk
   ```

   It prints:
   - `package`, `version_name`, `version_code` from the binary `AndroidManifest.xml` (read with androguard);
   - `bloks_versioning_id` from `assets/bundles.json`, a generated file that carries the bloks schema hash of that build;
   - `login_endpoints`: the bloks login URLs found in the `classes*.dex` strings, to spot a renamed login action.

   Example (458):

   ```json
   {
     "package": "com.instagram.barcelona",
     "version_name": "458.0.0.0.109",
     "version_code": "512807025",
     "bloks_versioning_id": "65a59e2caacc75714a71ee9ad57d9b53a93954f3a4ceca3b5329e72b58fc3cf9",
     "login_endpoints": ["https://i.instagram.com/api/v1/bloks/async_action/com.bloks.www.bloks.caa.login.async.send_login_request/"]
   }
   ```

3. **Update `THREADS_APP`** with `version_name`, `version_code` and `bloks_versioning_id`. The app id `3419628305025917` has not changed across versions.
4. **Verify with one test account,** through its usual proxy:
   - one `login()`;
   - then `users/<self>/usernameinfo/`, `text_feed/<self_id>/profile/` and `feed/text_post_app_timeline/` must all answer `status: ok`;
   - only then try an action.

To look for other endpoints, the same dex strings can be searched: `text_feed/…` paths, `accounts/…`, `fxcal/…`, bloks app names (`com.bloks.www.…`).

## 3. Reading failures

| Symptom | Meaning |
| --- | --- |
| 404 on a step inside the login flow (after `process_client_data_and_redirect`) | Wrong bloks versioning id / version code for the app id; refresh the identity |
| Login steps all 200, then `feed/reels_tray/` 404 | instagrapi's Instagram post-login routine ran; `ThreadsInstagrapiClient.login_flow` must stay overridden |
| `accounts/login/` "Anda menggunakan Instagram versi lama" | Old instagrapi (<3) or a forced old app version; use instagrapi ≥3.2.22 |
| `qe/sync/` 404 | Old instagrapi password-key fetch; fixed in instagrapi 3.x (`launcher/sync/`) |
| `login_required` on Threads endpoints | Token from the Instagram app identity, or an expired Threads session |
| `feedback_required` on a read | A web session sent to the mobile API, or an account under restriction; stop and check the account on web |
| Like returns ok but `has_liked` stays false | Read-back from the wrong thread item (use the item whose `pk` is the target) |

## 4. Request shapes that work

### Mobile (Threads app identity, `i.instagram.com/api/v1`, signed form bodies)

| Action | Request | Proof |
| --- | --- | --- |
| Read a post | `GET text_feed/<pk>/replies/`; pick the thread item whose `post.pk == <pk>` | `has_liked`, `like_count`, `repost_count` |
| Like | `POST media/<pk>_<owner_pk>/like/` (`media_id`, `_uid`, `_uuid`, `container_module=ig_text_feed_timeline`) | read-back `has_liked: true` |
| Reply | `POST media/configure_text_only_post/` (`text_post_app_info={"reply_control":0,"reply_id":<pk>}`, `caption`, `publish_mode=text_post`, `upload_id`, `device`, `_uid`, `_uuid`) | `media.code` |
| Repost | `POST repost/create_repost/` (`media_id`) | `repost_id` |
| Follow | `GET users/<username>/usernameinfo/`, then `POST friendships/create/<user_pk>/` (`user_id`) | `friendship_status.following` |

`<pk>` is the post shortcode decoded with the Instagram base64 alphabet (`threads_api.web.media_id_from_post_url`).

### Web (threads.com, browser cookies, curl_cffi impersonating Firefox)

- Open the post page first; it carries `fb_dtsg` (`DTSGInitialData`), `lsd` (`LSD`), `client_revision` and `versioningID`.
- **Like:** `POST /api/graphql` with `fb_api_req_friendly_name=useTHLikeMutationLikeMutation`, `doc_id=<LIKE_DOC_ID>`, `variables={"mediaID": "<pk>", "requestData": {...}}`, `fb_dtsg`, `lsd`, `jazoest`, `av=<ds_user_id>`. Proof: `data.record.media.has_liked`.
- **Reply:** `POST /api/v1/media/configure_text_only_post/` with `caption`, `publish_mode=text_post`, and `text_post_app_info` (`reply_id`, `entry_point=create_reply`, `composer_session_id`, `text_with_entities`), plus the headers `X-CSRFToken`, `X-IG-App-ID: 238260118697367`, `X-Bloks-Version-Id`, `X-Instagram-AJAX: <client_revision>`. Proof: `media.code`.
- **How the doc_id was found:** it lives in lazily loaded JS bundles, so the request was recorded from a real browser like:
  - Playwright `page.on("request")` in Camoufox;
  - read `fb_api_req_friendly_name` and `doc_id` from the form body.
  - When Threads deploys a new one, record it again and pass `ThreadsWebClient(like_doc_id=...)`.

## 5. Open leads (not called yet)

APK strings point at Instagram/Facebook → Threads SSO, which could turn an existing Instagram or web session into a Threads app session without a password login:
- markers: `THREADS_LOGIN_IG_SSO_LOGIN_API`, `THREADS_LOGIN_IG_SSO_CLIENT_FETCH`, `BarcelonaSsoLogin`, `InstagramSsoLoginUtil`;
- endpoints: `fxcal/get_sso_accounts/`, `fxcal/sso_login/`, `login/sso`, `accounts/fetch_onetap/`, `accounts/one_tap_app_login/`, `api/graphql/maa_sso_login/`.

## 6. Rules used during the research

- One proxy per account, the same for browser, web and mobile.
- At most one fresh login per account per experiment. Read the step log instead of retrying a failed login.
- Read-only requests first; actions only on posts the account has not touched, each with a read-back.
- Human pauses between requests; no tokens, cookies or passwords in logs or notes.
