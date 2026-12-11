import asyncio
import json
import logging
import random
import re
import secrets
import string
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Optional, Union
from urllib.parse import urlparse

from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from threads_api import reasons
from threads_api.web.errors import ThreadsWebAccountBlocked, ThreadsWebActionFailed, ThreadsWebSessionRejected

logger = logging.getLogger("threads_api.web")

THREADS_WEB_BASE_URL = "https://www.threads.com"
THREADS_WEB_APP_ID = "238260118697367"
THREADS_WEB_ASBD_ID = "359341"
THREADS_WEB_IMPERSONATE = "firefox133"
THREADS_WEB_LANGUAGE = "id-ID,id;q=0.9,en;q=0.5"
REQUEST_TIMEOUT_SECONDS = 30
LIKE_DOC_ID = "29134644422857818"
LIKE_FRIENDLY_NAME = "useTHLikeMutationLikeMutation"
REPOST_DOC_ID = "29581270998169101"
REPOST_FRIENDLY_NAME = "useTHCreateRepostMutation"
REPOST_MENU_DOC_ID = "40373937008888182"
REPOST_MENU_FRIENDLY_NAME = "BarcelonaRepostMenuPopoverQuery"
REPLY_ENTRY_POINT = "create_reply"
QUOTE_ENTRY_POINT = "create_quote"
POST_CONTAINER_MODULE = "ig_text_post_permalink"
POST_PAGE_NAV_CHAIN = "BarcelonaPostColumnPage:ig_text_post_permalink:1:via_cold_start"
VIEW_PAUSE_SECONDS = (4.0, 9.0)
MENU_PAUSE_SECONDS = (1.5, 4.0)
REPLY_THINK_PAUSE_SECONDS = (6.0, 12.0)
TYPING_SECONDS_PER_CHARACTER = (0.12, 0.25)
TYPING_PAUSE_LIMIT_SECONDS = 40.0
SHORTCODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
ACCOUNT_BLOCK_MARKERS = ("checkpoint_required", "challenge_required", "feedback_required", "consent_required", "suspended")
LOGGED_OUT_PAGE_MARKERS = ("not-logged-in", "loginForm")
BLOCKED_PAGE_PATHS = ("/challenge/", "/checkpoint/", "/accounts/suspended", "/auth_platform")
APPROVAL_PAGE_PATH = "/auth_platform/afad"
THREADS_HOSTS = frozenset({"threads.com", "www.threads.com", "threads.net", "www.threads.net"})
POST_PATH_PATTERN = re.compile(r"^/(?:@[A-Za-z0-9._]+/)?post/([A-Za-z0-9_-]+)/?$")


@dataclass(frozen=True)
class ThreadsWebPage:
    fb_dtsg: str
    lsd: str
    revision: str
    bloks_version: str


@dataclass(frozen=True)
class ThreadsWebResult:
    output: Union[str, bool]
    transferred_bytes: int


def post_code_from_url(post_url: str) -> str:
    parsed = urlparse(post_url.strip())
    match = POST_PATH_PATTERN.match(parsed.path)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in THREADS_HOSTS or match is None:
        raise ThreadsWebActionFailed("url is not a Threads post link")
    return match.group(1)


def media_id_from_post_url(post_url: str) -> str:
    code = post_code_from_url(post_url)[:11]
    media_id = 0
    for character in code:
        media_id = media_id * 64 + SHORTCODE_ALPHABET.index(character)
    return str(media_id)


def jazoest(value: str) -> str:
    return "2" + str(sum(ord(character) for character in value))


def web_session_id() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return ":".join("".join(secrets.choice(alphabet) for _ in range(6)) for _ in range(3))


def cookie_value(cookies: list, name: str) -> str:
    return next((cookie["value"] for cookie in cookies if cookie["name"] == name), "")


def parse_post_page(html: str) -> ThreadsWebPage:
    fb_dtsg = re.search(r'"DTSGInitialData",\[\],\{"token":"([^"]+)"', html)
    if fb_dtsg is None or any(marker in html for marker in LOGGED_OUT_PAGE_MARKERS):
        raise ThreadsWebSessionRejected("post page is not logged in")
    lsd = re.search(r'"LSD",\[\],\{"token":"([^"]+)"', html)
    revision = re.search(r'"client_revision":(\d+)', html)
    bloks_version = re.search(r'"versioningID":"([0-9a-f]+)"', html)
    if lsd is None or revision is None or bloks_version is None:
        raise ThreadsWebActionFailed("post page is missing the web tokens")
    return ThreadsWebPage(fb_dtsg.group(1), lsd.group(1), revision.group(1), bloks_version.group(1))


def raise_for_response(status_code: int, body: str) -> None:
    if status_code == 200:
        try:
            payload = json.loads(body) if body else {}
        except ValueError:
            return
        if not isinstance(payload, dict) or payload.get("status") != "fail":
            return
        raise_for_signal(status_code, " ".join(str(payload.get(key) or "") for key in ("message", "error_type")))
        raise ThreadsWebActionFailed("Threads answered status fail")
    raise_for_signal(status_code, body)
    if status_code == 429:
        raise ThreadsWebActionFailed("Threads rate limited the request (HTTP 429)", reasons.RATE_LIMITED)
    raise ThreadsWebActionFailed(f"Threads answered HTTP {status_code}")


def raise_for_signal(status_code: int, signal: str) -> None:
    lowered = signal.lower()
    if any(marker in lowered for marker in ACCOUNT_BLOCK_MARKERS):
        if "feedback_required" in lowered:
            reason = reasons.FEEDBACK_REQUIRED
        elif "suspended" in lowered:
            reason = reasons.SUSPENDED
        else:
            reason = reasons.CHECKPOINT
        raise ThreadsWebAccountBlocked(f"Threads blocked the account (HTTP {status_code})", reason)
    if status_code in (401, 403) or "login_required" in lowered:
        raise ThreadsWebSessionRejected(f"Threads rejected the saved session (HTTP {status_code})")


def blocked_page_reason(path: str, html: str) -> str:
    text = html.lower().replace("\u2019", "'").replace("’", "'")
    if reasons.ACCOUNT_CHALLENGE_PAGE_MARKER in html or any(label in text for label in reasons.HUMAN_VERIFICATION_LABELS):
        return reasons.HUMAN_VERIFICATION_REQUIRED
    if path.startswith("/accounts/suspended") or any(label in text for label in reasons.SUSPENDED_LABELS):
        return reasons.SUSPENDED
    return reasons.CHECKPOINT


def ignore_step(step: str) -> None:
    return None


class ThreadsWebClient:
    def __init__(
        self,
        session_factory: Callable[..., AsyncSession] = AsyncSession,
        like_doc_id: str = LIKE_DOC_ID,
        repost_doc_id: str = REPOST_DOC_ID,
        repost_menu_doc_id: str = REPOST_MENU_DOC_ID,
        impersonate: str = THREADS_WEB_IMPERSONATE,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.session_factory = session_factory
        self.like_doc_id = like_doc_id
        self.repost_doc_id = repost_doc_id
        self.repost_menu_doc_id = repost_menu_doc_id
        self.impersonate = impersonate
        self.timeout_seconds = timeout_seconds
        self.sleep = sleep

    async def like(
        self, cookies: list, proxy: str, post_url: str, on_step: Optional[Callable[[str], None]] = None
    ) -> ThreadsWebResult:
        on_step = on_step or ignore_step
        media_id = media_id_from_post_url(post_url)
        async with self._open_session(cookies, proxy) as session:
            transferred_bytes = [0]
            page = await self._view_post(session, post_url, transferred_bytes, on_step)
            await self._pause(VIEW_PAUSE_SECONDS)
            on_step("send_like")
            variables = {
                "mediaID": media_id,
                "requestData": {
                    "barcelona_source_reply_id_str": None,
                    "client_position": 0,
                    "container_module": POST_CONTAINER_MODULE,
                    "logging_info_token": None,
                    "nav_chain": POST_PAGE_NAV_CHAIN,
                    "query_text": None,
                    "search_session_id": None,
                    "serp_session_id": None,
                },
            }
            body = await self._graphql(session, cookies, post_url, page, LIKE_FRIENDLY_NAME, self.like_doc_id, variables, transferred_bytes)
            on_step("verify_like")
            try:
                has_liked = json.loads(body)["data"]["record"]["media"]["has_liked"]
            except (ValueError, KeyError, TypeError) as error:
                raise ThreadsWebActionFailed("like response has no has_liked field") from error
            if has_liked is not True:
                raise ThreadsWebActionFailed("like response says the post is not liked")
            logger.info("threads_web like done transferred_bytes=%s", transferred_bytes[0])
            return ThreadsWebResult(output=True, transferred_bytes=transferred_bytes[0])

    async def repost(
        self, cookies: list, proxy: str, post_url: str, on_step: Optional[Callable[[str], None]] = None
    ) -> ThreadsWebResult:
        on_step = on_step or ignore_step
        media_id = media_id_from_post_url(post_url)
        async with self._open_session(cookies, proxy) as session:
            transferred_bytes = [0]
            page = await self._view_post(session, post_url, transferred_bytes, on_step)
            await self._pause(VIEW_PAUSE_SECONDS)
            on_step("open_repost_menu")
            menu_variables = {"mediaID": media_id, "__relay_internal__pv__BarcelonaHasDearAlgoProductionrelayprovider": False}
            menu_body = await self._graphql(
                session, cookies, post_url, page, REPOST_MENU_FRIENDLY_NAME, self.repost_menu_doc_id, menu_variables, transferred_bytes
            )
            try:
                share_info = json.loads(menu_body)["data"]["media"]["text_post_app_info"]["share_info"]
                already_reposted = share_info["is_reposted_by_viewer"]
            except (ValueError, KeyError, TypeError) as error:
                raise ThreadsWebActionFailed("repost menu response has no share_info") from error
            if already_reposted is True:
                logger.info("threads_web repost skipped, already reposted")
                return ThreadsWebResult(output=True, transferred_bytes=transferred_bytes[0])
            if share_info.get("can_repost") is False:
                raise ThreadsWebActionFailed("Threads does not allow reposting this post")
            await self._pause(MENU_PAUSE_SECONDS)
            on_step("send_repost")
            variables = {"mediaID": media_id, "containerModule": POST_CONTAINER_MODULE}
            body = await self._graphql(session, cookies, post_url, page, REPOST_FRIENDLY_NAME, self.repost_doc_id, variables, transferred_bytes)
            on_step("verify_repost")
            try:
                reposted_post = json.loads(body)["data"]["record"]["repost"]["text_post_app_info"]["share_info"]["reposted_post"]
                reposted = reposted_post["text_post_app_info"]["share_info"]["is_reposted_by_viewer"]
            except (ValueError, KeyError, TypeError) as error:
                raise ThreadsWebActionFailed("repost response has no reposted post") from error
            if reposted is not True:
                raise ThreadsWebActionFailed("repost response says the post is not reposted")
            logger.info("threads_web repost done transferred_bytes=%s", transferred_bytes[0])
            return ThreadsWebResult(output=True, transferred_bytes=transferred_bytes[0])

    async def reply(
        self,
        cookies: list,
        proxy: str,
        username: str,
        post_url: str,
        text: str,
        on_step: Optional[Callable[[str], None]] = None,
    ) -> ThreadsWebResult:
        target_id = media_id_from_post_url(post_url)
        return await self._publish_text_post(
            "reply", cookies, proxy, username, post_url, text, {"entry_point": REPLY_ENTRY_POINT, "reply_id": target_id}, on_step
        )

    async def quote(
        self,
        cookies: list,
        proxy: str,
        username: str,
        post_url: str,
        text: str,
        on_step: Optional[Callable[[str], None]] = None,
    ) -> ThreadsWebResult:
        target_id = media_id_from_post_url(post_url)
        return await self._publish_text_post(
            "quote", cookies, proxy, username, post_url, text, {"entry_point": QUOTE_ENTRY_POINT, "quoted_post_id": target_id}, on_step
        )

    async def _publish_text_post(
        self,
        action: str,
        cookies: list,
        proxy: str,
        username: str,
        post_url: str,
        text: str,
        target: dict,
        on_step: Optional[Callable[[str], None]],
    ) -> ThreadsWebResult:
        on_step = on_step or ignore_step
        async with self._open_session(cookies, proxy) as session:
            transferred_bytes = [0]
            page = await self._view_post(session, post_url, transferred_bytes, on_step)
            await self._pause(REPLY_THINK_PAUSE_SECONDS)
            on_step(f"type_{action}")
            await self.sleep(min(len(text) * random.uniform(*TYPING_SECONDS_PER_CHARACTER), TYPING_PAUSE_LIMIT_SECONDS))
            on_step(f"send_{action}")
            session_id = web_session_id()
            text_post_app_info = {
                "community_flair_id": None,
                "composer_session_id": str(uuid.uuid4()),
                "entry_point": target["entry_point"],
                "excluded_inline_media_ids": "[]",
                "fediverse_composer_enabled": True,
                "is_genai_invocation_post": False,
                "is_reply_approval_enabled": False,
                "is_spoiler_media": False,
                "link_attachment_url": None,
                "link_preview_default_render_style": None,
                "quoted_post_id": target.get("quoted_post_id"),
                "reply_control": 0,
                "reply_id": target.get("reply_id"),
                "self_thread_context_id": str(uuid.uuid4()),
                "snippet_attachment": None,
                "special_effects_enabled_str": None,
                "tag_header": None,
                "text_with_entities": {"entities": [], "text": text},
            }
            form = {
                "audience": "default",
                "caption": text,
                "container_module": "ig_text_post_permalink",
                "creator_geo_gating_info": json.dumps({"whitelist_country_codes": []}),
                "is_upload_type_override_allowed": "1",
                "music_failures_supported": "1",
                "nav_chain": POST_PAGE_NAV_CHAIN,
                "publish_mode": "text_post",
                "should_include_permalink": "true",
                "text_post_app_info": json.dumps(text_post_app_info, ensure_ascii=False, separators=(",", ":")),
                "upload_id": str(int(time.time() * 1000)),
                "web_session_id": session_id,
                "jazoest": jazoest(cookie_value(cookies, "csrftoken")),
            }
            headers = {
                **self._action_headers(cookies, post_url),
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "X-Bloks-Version-Id": page.bloks_version,
                "X-Instagram-AJAX": page.revision,
                "X-Web-Session-ID": session_id,
            }
            body = await self._post(
                session, f"{THREADS_WEB_BASE_URL}/api/v1/media/configure_text_only_post/", form, headers, transferred_bytes
            )
            on_step(f"verify_{action}")
            try:
                response = json.loads(body)
            except ValueError as error:
                raise ThreadsWebActionFailed(f"{action} response is not JSON") from error
            if not isinstance(response, dict):
                raise ThreadsWebActionFailed(f"{action} response is not a JSON object")
            code = (response.get("media") or {}).get("code")
            if response.get("status") != "ok" or not code:
                raise ThreadsWebActionFailed(f"{action} response has no post code (status {response.get('status')!r})")
            logger.info("threads_web %s done transferred_bytes=%s", action, transferred_bytes[0])
            return ThreadsWebResult(output=f"{THREADS_WEB_BASE_URL}/@{username}/post/{code}", transferred_bytes=transferred_bytes[0])

    async def account_status(self, cookies: list, proxy: str) -> str:
        async with self._open_session(cookies, proxy) as session:
            try:
                response = await session.get(f"{THREADS_WEB_BASE_URL}/", headers={"Accept-Language": THREADS_WEB_LANGUAGE})
            except RequestException as error:
                raise ThreadsWebActionFailed(f"home page request failed: {type(error).__name__}", reasons.NETWORK) from error
        final_path = urlparse(str(getattr(response, "url", "") or "")).path
        if final_path.startswith(APPROVAL_PAGE_PATH):
            return reasons.APPROVAL_REQUIRED
        if any(final_path.startswith(blocked) for blocked in BLOCKED_PAGE_PATHS):
            return blocked_page_reason(final_path, response.text)
        if any(marker in response.text for marker in LOGGED_OUT_PAGE_MARKERS) or final_path.startswith("/login"):
            return reasons.SESSION_EXPIRED
        return reasons.ACTIVE

    def _open_session(self, cookies: list, proxy: str) -> AsyncSession:
        session = self.session_factory(impersonate=self.impersonate, proxy=proxy or None, timeout=self.timeout_seconds)
        for cookie in cookies:
            session.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"])
        return session

    async def _view_post(
        self, session: AsyncSession, post_url: str, transferred_bytes: list, on_step: Callable[[str], None]
    ) -> ThreadsWebPage:
        on_step("view_post")
        try:
            response = await session.get(post_url, headers={"Accept-Language": THREADS_WEB_LANGUAGE})
        except RequestException as error:
            raise ThreadsWebActionFailed(f"post page request failed: {type(error).__name__}", reasons.NETWORK) from error
        transferred_bytes[0] += len(response.content)
        final_path = urlparse(str(getattr(response, "url", "") or "")).path
        if any(final_path.startswith(blocked) for blocked in BLOCKED_PAGE_PATHS):
            raise ThreadsWebAccountBlocked(f"post page redirected to {final_path.split('?')[0]}", blocked_page_reason(final_path, response.text))
        raise_for_response(response.status_code, "")
        return parse_post_page(response.text)

    async def _graphql(
        self,
        session: AsyncSession,
        cookies: list,
        post_url: str,
        page: ThreadsWebPage,
        friendly_name: str,
        doc_id: str,
        variables: dict,
        transferred_bytes: list,
    ) -> str:
        form = {
            "av": cookie_value(cookies, "ds_user_id"),
            "__user": "0",
            "__a": "1",
            "__comet_req": "29",
            "fb_dtsg": page.fb_dtsg,
            "jazoest": jazoest(page.fb_dtsg),
            "lsd": page.lsd,
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": friendly_name,
            "variables": json.dumps(variables, separators=(",", ":")),
            "server_timestamps": "true",
            "doc_id": doc_id,
        }
        headers = {
            **self._action_headers(cookies, post_url),
            "Content-Type": "application/x-www-form-urlencoded",
            "X-FB-Friendly-Name": friendly_name,
            "X-FB-LSD": page.lsd,
        }
        return await self._post(session, f"{THREADS_WEB_BASE_URL}/api/graphql", form, headers, transferred_bytes)

    async def _post(self, session: AsyncSession, url: str, form: dict, headers: dict, transferred_bytes: list) -> str:
        try:
            response = await session.post(url, data=form, headers=headers)
        except RequestException as error:
            raise ThreadsWebActionFailed(f"action request failed: {type(error).__name__}", reasons.NETWORK) from error
        transferred_bytes[0] += len(response.content)
        raise_for_response(response.status_code, response.text)
        return response.text

    @staticmethod
    def _action_headers(cookies: list, post_url: str) -> dict:
        return {
            "Origin": THREADS_WEB_BASE_URL,
            "Referer": post_url,
            "Accept-Language": THREADS_WEB_LANGUAGE,
            "X-ASBD-ID": THREADS_WEB_ASBD_ID,
            "X-CSRFToken": cookie_value(cookies, "csrftoken"),
            "X-IG-App-ID": THREADS_WEB_APP_ID,
        }

    async def _pause(self, bounds: tuple) -> None:
        await self.sleep(random.uniform(*bounds))
