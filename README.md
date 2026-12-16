> As of October 1st 2023 this repository is archived, and no longer be maintained. 
---

# [<img src="https://raw.githubusercontent.com/danie1/threads-api/main/.github/logo.jpg" width="36" height="36" />](https://github.com/danie1) Meta's Threads.net API



[![Downdloads](https://pepy.tech/badge/threads-api)](https://pypi.org/project/threads-api/)
[![Version](https://img.shields.io/pypi/v/threads-api.svg?style=flat)](https://pypi.org/project/threads-api/)
[![Releases](https://img.shields.io/github/v/release/danie1/threads-api.svg)](https://github.com/danie1/threads-api/releases)
[![Python](https://img.shields.io/pypi/pyversions/threads-api.svg)](https://pypi.org/project/threads-api/) [![MIT License](https://img.shields.io/pypi/l/threads-api.svg?style=flat)](https://github.com/Danie1/threads-api/blob/main/LICENSE) 

[![Workflow Status](https://github.com/Danie1/threads-api/actions/workflows/python-tests.yml/badge.svg?branch=main)](https://github.com/Danie1/threads-api/actions/workflows/python-tests.yml)



> Unofficial, Reverse-Engineered Python client for Meta's [Threads](https://threads.net).

Inspired by [NPM Threads-API](https://github.com/junhoyeo/threads-api)

# Threads API - Python

Threads API is an unofficial Python client for Meta's Threads API. It allows you to interact with the API to login, read and publish posts, view who liked a post, retrieve user profile information, follow/unfollow and much more.

✅ Configurable underlying HTTP Client (`aiohttp` / `requests` / `instagrapi`'s client / implement your own)

✅ Authentication Methods supported via `instagrapi`

✅ Stores token and settings locally, to reduce login-attempts (*uses the same token for all authenticated requests for up to 24 hrs*)

✅ Pydantic structures for API responses (for IDE auto-completion) (at [types.py](https://github.com/Danie1/threads-api/blob/main/threads_api/src/types.py))

✅ Actively Maintained since Threads.net Release (responsive in Github Issues, try it out!)



> **Important Tip** Use the same `cached_token_path` for connections, to reduce the number of actual login attempts. When needed, threads-api will reconnect and update the file in `cached_token_path`.  

Table of content:

* [Demo](#demo)
* [Getting started](#getting-started)
  * [Installation](#installation)
  * [Set Log Level & Troubleshooting](#set-desired-log-level)
  * [Set HTTP Client](#choose-a-different-http-client)
* [Supported Features](#supported-features)
* [Usage Examples](#usage-examples)
* [Roadmap](#📌-roadmap)
* [Contributions](#contributing-to-danie1threads-api)
* [License](#license)

# Mobile client (Threads app API)

`threads_api.mobile.ThreadsMobileClient` logs in as the Threads Android app and likes, replies, quotes, reposts and follows through `i.instagram.com/api/v1`. Install with `pip install "threads-api[mobile]"` (instagrapi >= 3.2.22: bloks login and the curl_cffi transport).

- **Identity:** the Threads app 458.0.0.0.109 (version code `512807025`, its bloks versioning id), app id `3419628305025917`, and a `Barcelona …` user-agent built from the device. Locale `id_ID`, country `ID`, UTC+7 by default.
- **Device:** the phone model and the device ids (`android_device_id`, `uuid`, `phone_id`, `advertising_id`) come from the username, and so does the USDID signing key (`X-Meta-Usdid`), so a fresh login without a saved session shows the same phone every time. A saved session keeps its own device. When Threads rejects the device registration (USDID), the one retry moves to a new random device and USDID key, which is what got the refused accounts logged in. `DEVICE_IDENTITY_VERSION` changes the ids of every account.
- **Login:** instagrapi's bloks CAA login with TOTP. The post-login routine is a Threads cold start instead of Instagram's reels tray, which the Threads app answers with 404.
- **Session:** `login()` returns the settings; save them and use `load_session(settings, proxy)` next time instead of logging in again. The Barcelona user-agent is re-applied after loading.
- **Actions** read the post (`text_feed/<id>/replies/`) first and pause like a person:
  - `like(url)`: skips an already liked post and checks `has_liked` after;
  - `reply(url, text)`: returns the reply URL;
  - `quote(url, text)`: posts a quote of the post and returns the new post URL;
  - `repost(url)`;
  - `follow(username)`: reads the follow state first (`friendships/show/<id>/`) and sends no request for an account already followed or requested;
  - `post(text, media_paths=())`: an original post, returns its URL. One image is a photo post (`configure_text_post_app_feed`), one MP4 video a video post (upload to `rupload_igvideo` with `is_threads`, cover upload, `upload_finish/?video=1`, then `configure_text_post_app_feed/?video=1`), and 2–20 images or videos a carousel (`configure_text_post_app_sidecar`) in the given order. Files are JPEG, PNG, WebP or MP4, checked before any request. Videos need `ffmpeg` (`FFMPEG_PATH` or on `PATH`) for the cover frame; `upload_finish` and the configure call are retried while Threads is still transcoding.
- **Reads** (for warm-up sessions), each one request batch like the app makes on that screen:
  - `get_timeline(max_id)`: one page of the home feed; each post has `post_url`, `code`, `media_id`, `username`, `user_id`, and `has_liked` / `following` when the feed carries them (otherwise `None`);
  - `view_post(url)`: the post and its replies (`text_feed/<id>/replies/`);
  - `view_profile(username)`: the follow state and the account's threads (`usernameinfo`, `friendships/show/<id>/`, `text_feed/<id>/profile/`);
  - `get_notifications()`: the notifications count, without marking them seen (`text_feed/text_app_notifications/`).
- **Errors** (`threads_api.mobile.errors`):
  - `ThreadsMobileLoginFailed`: credentials or login flow;
  - `ThreadsMobileSessionRejected`: re-login needed;
  - `ThreadsMobileAccountBlocked`: challenge, feedback or suspension;
  - `ThreadsMobileActionFailed`: other failures.
- Sessions are client-specific: a threads.com browser session does not work here (`feedback_required`), and an Instagram-app session is rejected (`login_required`).
- When Meta ships a new app build and logins start failing inside the flow, refresh `THREADS_APP` from the base APK: `pip install "androguard>=4.1,<5"` (or `poetry install --with apk`), then `python scripts/threads_app_identity.py threads-base.apk`. It prints `version_name` (→ `THREADS_APP["app_version"]`), `version_code`, `bloks_versioning_id` and the bloks login actions, without installing or running the APK, and exits with an error on a bundle, a config split or an ambiguous bloks id.

```python
from threads_api.mobile import ThreadsMobileClient

client = ThreadsMobileClient()
settings = await client.login("my_username", "password", "TOTP_SECRET", proxy)
await client.like("https://www.threads.com/@user/post/CODE")
reply = await client.reply("https://www.threads.com/@user/post/CODE", "nice post")
print(reply.output)
```

# Web client (no browser)

`threads_api.web.ThreadsWebClient` likes, replies to and quotes Threads posts through the threads.com web API, without a browser. It is separate from the mobile `ThreadsAPI` client below and needs only `curl_cffi`. The mobile client's dependencies are in the `mobile` extra: `pip install "threads-api[mobile]"`.

- **Session:** the cookies of a logged-in threads.com browser session (Playwright `context.cookies()` format: `name`, `value`, `domain`). The client does not log in.
- **Transport:** `curl_cffi` impersonating Firefox (`impersonate="firefox133"`), through the proxy you pass. Use the same proxy the session logged in with.
- **Human pacing:** it opens the post page first (for the `fb_dtsg` / `lsd` tokens), then waits a random pause before acting. A reply or quote also waits for a typing time that grows with the text length (capped at 40 s).
- **Like:** GraphQL `useTHLikeMutationLikeMutation`. Succeeds only when the response says `has_liked: true`. The persisted query id changes when Threads deploys; pass the new one with `ThreadsWebClient(like_doc_id=...)`.
- **Reply:** `POST /api/v1/media/configure_text_only_post/` with `reply_id`. Returns the new post URL.
- **Quote:** the same endpoint with `quoted_post_id` and `entry_point=create_quote` (`quote(cookies, proxy, username, url, text)`). Returns the new post URL.
- **Errors** (`threads_api.web.errors`):
  - `ThreadsWebSessionRejected`: logged out or expired cookies.
  - `ThreadsWebAccountBlocked`: checkpoint, challenge or action block.
  - `ThreadsWebActionFailed`: anything else, such as an HTTP error, missing tokens or an unexpected response.
  - All of them extend `ThreadsWebError`.

```python
from threads_api.web import ThreadsWebClient

client = ThreadsWebClient()
await client.like(cookies, proxy, "https://www.threads.com/@user/post/CODE")
result = await client.reply(cookies, proxy, "my_username", "https://www.threads.com/@user/post/CODE", "nice post")
print(result.output, result.transferred_bytes)
```

# Demo
<img src="https://raw.githubusercontent.com/Danie1/threads-api/main/.github/user_example2.jpg" alt="drawing" width="500"/>

## Getting Started

### 📦 Installation
```bash
pip install threads-api
```
or
```bash
poetry add threads-api
```

Example using threads-api to post to Threads.net:
``` python
from threads_api.src.threads_api import ThreadsAPI
import asyncio
import os
from dotenv import load_dotenv

load_dotenv()

async def post():
    api = ThreadsAPI()
    
    await api.login(os.environ.get('INSTAGRAM_USERNAME'), os.environ.get('INSTAGRAM_PASSWORD'), cached_token_path=".token")
    result = await api.post(caption="Posting this from the Danie1/threads-api!", image_path=".github/logo.jpg")


    if result:
        print("Post has been successfully posted")
    else:
        print("Unable to post.")
    
    await api.close_gracefully()
    

async def main():
    await post()

# Run the main function
asyncio.run(main())
```

## Customize HTTP Client
Each HTTP client brings to the table different functionality. Use whichever you like, or implement your own wrapper.

Usage:
``` python
api = ThreadsAPI(http_session_class=AioHTTPSession) # default
# or
api = ThreadsAPI(http_session_class=RequestsSession)
# or
api = ThreadsAPI(http_session_class=InstagrapiSession)
```

## Set Desired Log Level
Threads-API reads the environment variable ```LOG_LEVEL``` and sets the log-level according to its value.

Possible values include: ```DEBUG, INFO, WARNING, ERROR, CRITICAL```

**Log Level defaults to WARNING when not set.**

Useful to know:
``` bash
# Set Info (Prints general flow)
export LOG_LEVEL=INFO
```

``` bash
# Set Debug (Prints HTTP Requests + HTTP Responses)
export LOG_LEVEL=DEBUG
```

<details>
  <summary>Example of Request when LOG_LEVEL=DEBUG</summary>

``` bash
<---- START ---->
Keyword arguments:
  [title]: ["PUBLIC REQUEST"]
  [type]: ["GET"]
  [url]: ["https://www.instagram.com/instagram"]
  [headers]: [{
    "Authority": "www.threads.net",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Cache-Control": "no-cache",
    "Content-Type": "application/x-www-form-urlencoded",
    "Origin": "https://www.threads.net",
    "Pragma": "no-cache",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "cross-site",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_13_6) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/11.1.2 Safari/605.1.15",
    "X-ASBD-ID": "129477",
    "X-IG-App-ID": "238260118697367"
}]
<---- END ---->

```

</details>

### Troubleshooting threads-api
Upon unexpected error, or upon receiving an exception with:  `Oops, this is an error that hasn't yet been properly handled.\nPlease open an issue on Github at https://github.com/Danie1/threads-api.`

Please open a Github Issue with all of the information you can provide, which includes the last Request and Response (Set `LOG_LEVEL=DEBUG`)

# Supported Features
- [x] ✅ Pydantic typing API responses at [types.py](https://github.com/Danie1/threads-api/blob/main/threads_api/src/types.py)
- [x] ✅ Login functionality, including 2FA 🔒
  - [x] ✅ Cache login token securely (reduce login requests / due to restrictive limits)
  - [x] ✅ Saves settings locally, such as device information and timezone to use along your sessions
- [x] ✅ Read recommended posts from timeline (Requires Login 🔒)
- [x] ✅ Write Posts (Requires Login 🔒)
  - [x] ✅ Posts with just text
  - [x] ✅ Posts and quote another post
  - [x] ✅ Posts with text and an image
  - [x] ✅ Posts with text and multiple images
  - [x] ✅ Posts with text that shares a url
  - [x] ✅ Repost a post
  - [x] ✅ Reply to Posts
- [x] ✅ Perform Actions (Requires Login 🔒)
  - [x] ✅ Like Posts
  - [x] ✅ Unlike Posts
  - [x] ✅ Delete post
  - [x] ✅ Delete repost
  - [x] ✅ Follow User
  - [x] ✅ Unfollow User
  - [x] ✅ Block User
  - [x] ✅ Unblock User
  - [x] ✅ Restrict User
  - [x] ✅ Unrestrict User
  - [x] ✅ Mute User
  - [x] ✅ Unmute User
  - [x] ✅ Search for users
  - [x] ✅ Get Recommended Users
  - [x] ✅ Get Notifications (`replies` / `mentions` / `verified`)
  - [x] ✅ Read a user's followers list
  - [x] ✅ Read a user's following list
- [x] ✅ Read Public Data
  - [x] ✅ Read a user_id (eg. `314216`) via username(eg. `zuck`)
  - [x] ✅ Read a user's profile info
  - [x] ✅ Read list of a user's Threads
  - [x] ✅ Read list of a user's Replies
  - [x] ✅ Read Post and a list of its Replies
  - [x] ✅ View who liked a post
- [x] ✅  CI/CD
  - [x] ✅  GitHub Actions Pipeline
- [x] ✅  HTTP Clients
  - [x] ✅  AioHTTP
  - [x] ✅  Requests
  - [x] ✅  Instagrapi

## Usage Examples
View [examples/public_api_examples.py](https://github.com/Danie1/threads-api/blob/main/examples/public_api_examples.py) for Public API code examples. 

Run as:
``` bash
python3 examples/public_api_examples.py
```

View [examples/private_api_examples.py](https://github.com/Danie1/threads-api/blob/main/examples/private_api_examples.py) for Private API code examples.  (🔒 Requires Authentication 🔒)

Run as:
```
USERNAME=<Instagram Username> PASSWORD=<Instagram Password> python3 examples/private_api_examples.py
```

> **Note:**
> At the end of the file you will be able to uncomment and run the individual examples with ease.

## 📌 Roadmap
- [ ] 🚧 Share a video
- [ ] 🚧 Documentation Improvements
- [ ] 🚧 Add coverage Pytest + Coverage Widget to README


# Contributing to Danie1/threads-api
## Getting Started

With Poetry (*Recommended*)
``` bash
# Step 1: Clone the project
git clone git@github.com:Danie1/threads-api.git

# Step 2: Install dependencies to virtual environment
poetry install

# Step 3: Activate virtual environment
poetry shell
```
or

Without Poetry

``` bash
# Step 1: Clone the project
git clone git@github.com:Danie1/threads-api.git

# Step 2: Create virtual environment
python3 -m venv env

# Step 3 (Unix/MacOS): Activate virtual environment
source env/bin/activate # Unix/MacOS

# Step 3 (Windows): Activate virtual environment
.\env\Scripts\activate # Windows

# Step 4: Install dependencies
pip install -r requirements.txt
```

# License
This project is licensed under the MIT license.
