import json

import pytest

from threads_api.web import (
    LIKE_DOC_ID,
    QUOTE_ENTRY_POINT,
    REPOST_DOC_ID,
    REPOST_MENU_DOC_ID,
    ThreadsWebAccountBlocked,
    ThreadsWebActionFailed,
    ThreadsWebClient,
    ThreadsWebSessionRejected,
    media_id_from_post_url,
    parse_post_page,
    raise_for_response,
)

LOGGED_IN_POST_HTML = (
    '["DTSGInitialData",[],{"token":"dtsg-token"}]["LSD",[],{"token":"lsd-token"}]'
    '"client_revision":1056469258,"versioningID":"c879256a"'
)
COOKIES = [
    {"name": "sessionid", "value": "session", "domain": ".threads.com"},
    {"name": "csrftoken", "value": "csrf", "domain": ".threads.com"},
    {"name": "ds_user_id", "value": "63083189722", "domain": ".threads.com"},
]
POST_URL = "https://www.threads.com/@author/post/B1LbfVPlwIA"


class FakeResponse:
    def __init__(self, status_code, text, url="https://www.threads.com/@author/post/B1LbfVPlwIA"):
        self.status_code = status_code
        self.text = text
        self.content = text.encode()
        self.url = url


class FakeCookieJar:
    def __init__(self):
        self.values = {}

    def set(self, name, value, domain):
        self.values[name] = value


class FakeSession:
    def __init__(self, page, action):
        self.page = page
        self.action = action
        self.cookies = FakeCookieJar()
        self.posts = []
        self.options = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exception_info):
        return None

    async def get(self, url, headers):
        return self.page

    async def post(self, url, data, headers):
        self.posts.append((url, data, headers))
        return self.action.pop(0) if isinstance(self.action, list) else self.action


async def no_sleep(seconds):
    return None


def make_client(action, page=None, **options):
    session = FakeSession(page or FakeResponse(200, LOGGED_IN_POST_HTML), action)

    def session_factory(**session_options):
        session.options = session_options
        return session

    return ThreadsWebClient(session_factory=session_factory, sleep=no_sleep, **options), session


def test_media_id_from_post_url_decodes_the_shortcode():
    assert media_id_from_post_url(POST_URL) == "2110901750722920960"
    assert media_id_from_post_url("https://www.threads.com/@author/post/B-fKL9qpeab/") == "2278584739065882267"


@pytest.mark.parametrize(
    ("html", "expected_error"),
    [
        ('["LSD",[],{"token":"lsd-token"}]', ThreadsWebSessionRejected),
        (LOGGED_IN_POST_HTML + '<div class="not-logged-in">', ThreadsWebSessionRejected),
        ('["DTSGInitialData",[],{"token":"dtsg-token"}]', ThreadsWebActionFailed),
    ],
)
def test_parse_post_page_rejects_logged_out_or_incomplete_pages(html, expected_error):
    with pytest.raises(expected_error):
        parse_post_page(html)


def test_parse_post_page_reads_the_web_tokens():
    page = parse_post_page(LOGGED_IN_POST_HTML)

    assert (page.fb_dtsg, page.lsd, page.revision, page.bloks_version) == ("dtsg-token", "lsd-token", "1056469258", "c879256a")


@pytest.mark.parametrize(
    ("status_code", "body", "expected_error"),
    [
        (200, "{}", None),
        (200, '{"status":"ok","media":{"caption":{"text":"akun saya pernah suspended, checkpoint_required"}}}', None),
        (403, "{}", ThreadsWebSessionRejected),
        (200, '{"status":"fail","message":"login_required"}', ThreadsWebSessionRejected),
        (200, '{"status":"fail","message":"feedback_required"}', ThreadsWebAccountBlocked),
        (200, '{"status":"fail","message":"Maaf"}', ThreadsWebActionFailed),
        (400, '{"message":"checkpoint_required"}', ThreadsWebAccountBlocked),
        (400, '{"message":"feedback_required","spam":true}', ThreadsWebAccountBlocked),
        (429, "{}", ThreadsWebActionFailed),
        (500, "{}", ThreadsWebActionFailed),
    ],
)
def test_raise_for_response_classifies_threads_answers(status_code, body, expected_error):
    if expected_error is None:
        raise_for_response(status_code, body)
    else:
        with pytest.raises(expected_error):
            raise_for_response(status_code, body)


@pytest.mark.asyncio
@pytest.mark.parametrize("like_doc_id", [None, "1234567890"])
async def test_like_sends_the_like_mutation_and_checks_has_liked(like_doc_id):
    options = {"like_doc_id": like_doc_id} if like_doc_id else {}
    client, session = make_client(FakeResponse(200, '{"data":{"record":{"media":{"has_liked":true}}}}'), **options)
    steps = []

    result = await client.like(COOKIES, "http://proxy.example:5000", POST_URL, steps.append)

    url, form, headers = session.posts[0]
    assert result.output is True and result.transferred_bytes > 0
    assert url == "https://www.threads.com/api/graphql"
    assert form["doc_id"] == (like_doc_id or LIKE_DOC_ID) and form["av"] == "63083189722"
    assert json.loads(form["variables"])["mediaID"] == "2110901750722920960"
    assert (headers["X-FB-LSD"], headers["X-CSRFToken"]) == ("lsd-token", "csrf")
    assert session.options["proxy"] == "http://proxy.example:5000"
    assert session.cookies.values["sessionid"] == "session"
    assert steps == ["view_post", "send_like", "verify_like"]


@pytest.mark.asyncio
async def test_like_fails_when_the_post_is_not_liked():
    client, _ = make_client(FakeResponse(200, '{"data":{"record":{"media":{"has_liked":false}}}}'))

    with pytest.raises(ThreadsWebActionFailed):
        await client.like(COOKIES, "", POST_URL)



def repost_menu(reposted, can_repost=True):
    share_info = {"is_reposted_by_viewer": reposted, "can_repost": can_repost}
    return FakeResponse(200, json.dumps({"data": {"media": {"text_post_app_info": {"share_info": share_info}}}}))


def repost_record(reposted):
    reposted_post = {"text_post_app_info": {"share_info": {"is_reposted_by_viewer": reposted}}}
    return FakeResponse(200, json.dumps({"data": {"record": {"repost": {"text_post_app_info": {"share_info": {"reposted_post": reposted_post}}}}}}))


@pytest.mark.asyncio
async def test_repost_checks_the_menu_then_sends_the_repost_mutation():
    client, session = make_client([repost_menu(False), repost_record(True)])
    steps = []

    result = await client.repost(COOKIES, "", POST_URL, steps.append)

    (_, menu_form, _), (url, form, headers) = session.posts
    assert result.output is True
    assert menu_form["doc_id"] == REPOST_MENU_DOC_ID
    assert url == "https://www.threads.com/api/graphql" and form["doc_id"] == REPOST_DOC_ID
    assert json.loads(form["variables"]) == {"mediaID": "2110901750722920960", "containerModule": "ig_text_post_permalink"}
    assert headers["X-FB-Friendly-Name"] == "useTHCreateRepostMutation"
    assert steps == ["view_post", "open_repost_menu", "send_repost", "verify_repost"]


@pytest.mark.asyncio
async def test_repost_does_not_send_when_the_post_is_already_reposted():
    client, session = make_client([repost_menu(True)])

    result = await client.repost(COOKIES, "", POST_URL)

    assert result.output is True and len(session.posts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("responses", [[repost_menu(False), repost_record(False)], [repost_menu(False, can_repost=False)], [FakeResponse(200, "{}")]])
async def test_repost_fails_when_threads_does_not_confirm_or_allow_it(responses):
    client, _ = make_client(responses)

    with pytest.raises(ThreadsWebActionFailed):
        await client.repost(COOKIES, "", POST_URL)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, expected_reply_id, expected_quoted_post_id, expected_entry_point",
    [("reply", "2110901750722920960", None, "create_reply"), ("quote", None, "2110901750722920960", QUOTE_ENTRY_POINT)],
)
async def test_reply_and_quote_post_a_text_post_linked_to_the_target_and_return_its_url(
    action, expected_reply_id, expected_quoted_post_id, expected_entry_point
):
    client, session = make_client(FakeResponse(200, '{"status":"ok","media":{"code":"DgR2fuXH4vr"}}'))

    result = await getattr(client, action)(COOKIES, "", "threads_user", POST_URL, "Mantap!")

    url, form, headers = session.posts[0]
    app_info = json.loads(form["text_post_app_info"])
    assert result.output == "https://www.threads.com/@threads_user/post/DgR2fuXH4vr"
    assert url == "https://www.threads.com/api/v1/media/configure_text_only_post/"
    assert (form["caption"], app_info["reply_id"], app_info["quoted_post_id"], app_info["entry_point"]) == (
        "Mantap!",
        expected_reply_id,
        expected_quoted_post_id,
        expected_entry_point,
    )
    assert headers["X-Instagram-AJAX"] == "1056469258"


@pytest.mark.asyncio
async def test_reply_fails_without_a_post_code():
    client, _ = make_client(FakeResponse(200, '{"status":"fail","message":"Maaf"}'))

    with pytest.raises(ThreadsWebActionFailed):
        await client.reply(COOKIES, "", "threads_user", POST_URL, "Mantap!")


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://www.threads.com/@author", "https://evil.example/@author/post/B1LbfVPlwIA", "javascript:alert(1)"])
async def test_like_rejects_non_post_urls_before_any_request(url):
    client, session = make_client(FakeResponse(200, "{}"))

    with pytest.raises(ThreadsWebActionFailed):
        await client.like(COOKIES, "", url)

    assert session.posts == [] and session.options == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "html", "expected_reason"),
    [
        ("https://www.threads.com/challenge/?next=%2F", LOGGED_IN_POST_HTML, "checkpoint"),
        ("https://www.threads.com/accounts/suspended/?next=%2F", '{"__dr":"BarcelonaUFACRoot.entrypoint"}', "human_verification_required"),
        ("https://www.threads.com/accounts/suspended/", "Kami menangguhkan akun Anda", "suspended"),
    ],
)
async def test_post_page_redirected_to_a_block_page_is_an_account_block_with_its_reason(url, html, expected_reason):
    client, _ = make_client(FakeResponse(200, "{}"), page=FakeResponse(200, html, url=url))

    with pytest.raises(ThreadsWebAccountBlocked) as error_info:
        await client.like(COOKIES, "", POST_URL)

    assert error_info.value.reason == expected_reason


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "html", "expected_status"),
    [
        ("https://www.threads.com/", LOGGED_IN_POST_HTML, "active"),
        ("https://www.threads.com/auth_platform/afad/?apc=token", "", "approval_required"),
        ("https://www.threads.com/accounts/suspended/", '{"__dr":"BarcelonaUFACRoot.entrypoint"}', "human_verification_required"),
        ("https://www.threads.com/login/", '<div id="loginForm"></div>', "session_expired"),
    ],
)
async def test_account_status_reads_where_the_home_page_lands(url, html, expected_status):
    client, _ = make_client(FakeResponse(200, "{}"), page=FakeResponse(200, html, url=url))

    assert await client.account_status(COOKIES, "") == expected_status


@pytest.mark.asyncio
async def test_reply_rejects_a_json_response_that_is_not_an_object():
    client, _ = make_client(FakeResponse(200, '["ok"]'))

    with pytest.raises(ThreadsWebActionFailed):
        await client.reply(COOKIES, "", "threads_user", POST_URL, "Mantap!")
