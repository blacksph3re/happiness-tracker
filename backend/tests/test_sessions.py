"""Sign-ins as rows: rotation, expiry, reuse, and the signed-in devices list.

Time is moved the way it really passes for a session: by its stored timestamps
falling behind. Tokens are real JWTs checked against the real clock, so the
rows are aged rather than the clock advanced.
"""

import sqlite3
from datetime import UTC, datetime, timedelta

import jwt as pyjwt
import pytest

from .conftest import make_user

ADMIN = {"username": "admin", "password": "admin-password"}


def sign_in(client, device=None, **credentials):
    """Sign in and return the token pair."""
    body = {**ADMIN, **credentials}
    if device is not None:
        body["device"] = device
    response = client.post("/api/login", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def bearer(tokens):
    """Return headers presenting a pair's access token."""
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def refresh(client, tokens):
    """Present a pair's refresh token and return the response."""
    return client.post("/api/refresh", json={"refresh_token": tokens["refresh_token"]})


def claims(token):
    """Decode a token the server issued."""
    from config import get_settings

    return pyjwt.decode(token, get_settings().signing_key, algorithms=["HS256"])


def age(tmp_path, sid, column, by):
    """Move one session's stored timestamp `by` into the past."""
    with sqlite3.connect(tmp_path / "test.db") as db:
        db.execute(
            f"UPDATE login_sessions SET {column} = datetime({column}, ?) WHERE id = ?",
            (f"-{int(by.total_seconds())} seconds", sid),
        )


def listed(client, tokens):
    """Return the devices list as the holder of `tokens` sees it."""
    response = client.get("/api/me/sessions", headers=bearer(tokens))
    assert response.status_code == 200, response.text
    return response.json()


def test_signing_in_starts_one_session_named_as_the_device_said(client):
    tokens = sign_in(client, device="Safari on iPhone · app")

    sessions = listed(client, tokens)
    assert [(one["label"], one["current"]) for one in sessions] == [
        ("Safari on iPhone · app", True)
    ]
    # Both halves of the pair name it.
    sid = sessions[0]["id"]
    assert claims(tokens["access_token"])["sid"] == sid
    assert claims(tokens["refresh_token"])["sid"] == sid


def test_a_device_name_is_optional_and_bounded(client):
    assert listed(client, sign_in(client))[0]["label"] is None
    refused = client.post("/api/login", json={**ADMIN, "device": "x" * 81})
    assert refused.status_code == 422


def test_each_sign_in_is_its_own_session_and_only_the_caller_is_current(client):
    phone = sign_in(client, device="Phone")
    laptop = sign_in(client, device="Laptop")

    seen_by_laptop = listed(client, laptop)
    assert {one["label"]: one["current"] for one in seen_by_laptop} == {
        "Laptop": True,
        "Phone": False,
    }
    # This device first.
    assert seen_by_laptop[0]["label"] == "Laptop"
    assert listed(client, phone)[0]["label"] == "Phone"


def test_a_refresh_hands_out_a_new_pair_and_both_halves_work(client):
    tokens = sign_in(client)

    renewed = refresh(client, tokens)

    assert renewed.status_code == 200, renewed.text
    pair = renewed.json()
    assert pair["refresh_token"] != tokens["refresh_token"]
    assert (
        claims(pair["refresh_token"])["gen"]
        == claims(tokens["refresh_token"])["gen"] + 1
    )
    assert client.get("/api/me", headers=bearer(pair)).status_code == 200
    assert refresh(client, pair).status_code == 200


def test_the_previous_refresh_token_is_answered_again_within_the_minute(client):
    # A lost reply, or two tabs refreshing at once: the old token comes back.
    tokens = sign_in(client)
    first = refresh(client, tokens).json()

    again = refresh(client, tokens)

    assert again.status_code == 200, again.text
    retried = again.json()
    # The same generation as the reply it repeats, and the session goes on.
    assert (
        claims(retried["refresh_token"])["gen"] == claims(first["refresh_token"])["gen"]
    )
    assert client.get("/api/me", headers=bearer(retried)).status_code == 200
    assert client.get("/api/me", headers=bearer(first)).status_code == 200
    assert len(listed(client, first)) == 1


def test_the_previous_refresh_token_after_the_minute_ends_the_session(client, tmp_path):
    tokens = sign_in(client)
    first = refresh(client, tokens).json()
    sid = claims(first["access_token"])["sid"]
    age(tmp_path, sid, "refreshed_at", timedelta(seconds=61))

    assert refresh(client, tokens).status_code == 401
    # A copy was in use: nobody holding any token of it is let in.
    assert client.get("/api/me", headers=bearer(first)).status_code == 401
    assert refresh(client, first).status_code == 401


def test_a_refresh_token_two_generations_old_ends_the_session(client):
    # The thief who refreshed first is shut out with everybody else.
    tokens = sign_in(client)
    first = refresh(client, tokens).json()
    second = refresh(client, first).json()

    assert refresh(client, tokens).status_code == 401
    assert client.get("/api/me", headers=bearer(second)).status_code == 401
    assert refresh(client, second).status_code == 401
    # Signing in again is a new session, and the ended one is not listed.
    fresh = sign_in(client)
    assert [one["current"] for one in listed(client, fresh)] == [True]


def test_a_session_used_within_every_fortnight_lives_on(client, tmp_path):
    tokens = sign_in(client)
    sid = claims(tokens["access_token"])["sid"]
    age(tmp_path, sid, "created_at", timedelta(days=60))
    age(tmp_path, sid, "refreshed_at", timedelta(days=13, hours=23))

    renewed = refresh(client, tokens)
    assert renewed.status_code == 200, renewed.text
    # Each use restarts the fortnight: another 13 days on, it still renews.
    age(tmp_path, sid, "refreshed_at", timedelta(days=13, hours=23))
    again = refresh(client, renewed.json())

    assert again.status_code == 200, again.text
    assert client.get("/api/me", headers=bearer(again.json())).status_code == 200


def test_a_session_unused_for_a_fortnight_is_over(client, tmp_path):
    tokens = sign_in(client)
    sid = claims(tokens["access_token"])["sid"]
    other = sign_in(client)
    age(tmp_path, sid, "refreshed_at", timedelta(days=14, seconds=1))

    assert refresh(client, tokens).status_code == 401
    assert client.get("/api/me", headers=bearer(tokens)).status_code == 401
    assert [one["id"] for one in listed(client, other)] == [
        claims(other["access_token"])["sid"]
    ]


def test_a_session_in_daily_use_ends_a_year_after_it_signed_in(client, tmp_path):
    tokens = sign_in(client)
    sid = claims(tokens["access_token"])["sid"]
    age(tmp_path, sid, "created_at", timedelta(days=365, seconds=1))

    assert refresh(client, tokens).status_code == 401
    assert client.get("/api/me", headers=bearer(tokens)).status_code == 401


def test_a_refresh_token_expires_when_its_session_would(client, tmp_path):
    from config import get_settings

    settings = get_settings()
    tokens = sign_in(client)
    issued = claims(tokens["refresh_token"])
    assert issued["exp"] - issued["iat"] == pytest.approx(
        settings.refresh_ttl.total_seconds(), abs=2
    )

    # Close to its year, the fortnight would outrun it: the year binds.
    sid = issued["sid"]
    age(tmp_path, sid, "created_at", timedelta(days=360))
    renewed = claims(refresh(client, tokens).json()["refresh_token"])
    assert renewed["exp"] - renewed["iat"] == pytest.approx(
        timedelta(days=5).total_seconds(), abs=2
    )


def test_signing_out_another_device_ends_it_at_once(client):
    phone = sign_in(client, device="Phone")
    laptop = sign_in(client, device="Laptop")
    phone_sid = claims(phone["access_token"])["sid"]

    ended = client.delete(f"/api/me/sessions/{phone_sid}", headers=bearer(laptop))

    assert ended.status_code == 204
    assert client.get("/api/me", headers=bearer(phone)).status_code == 401
    assert refresh(client, phone).status_code == 401
    assert [one["label"] for one in listed(client, laptop)] == ["Laptop"]


def test_a_device_can_end_its_own_session(client):
    # Which is what signing out does.
    tokens = sign_in(client)
    sid = claims(tokens["access_token"])["sid"]

    assert (
        client.delete(f"/api/me/sessions/{sid}", headers=bearer(tokens)).status_code
        == 204
    )
    assert client.get("/api/me", headers=bearer(tokens)).status_code == 401
    assert refresh(client, tokens).status_code == 401


def test_an_ended_session_s_tokens_stay_dead_when_the_next_sign_in_arrives(client):
    # SQLite hands a deleted highest id to the next row unless told not to, and
    # the next sign-in would then answer to the tokens of the one that ended.
    ended = sign_in(client)
    sid = claims(ended["access_token"])["sid"]
    assert (
        client.delete(f"/api/me/sessions/{sid}", headers=bearer(ended)).status_code
        == 204
    )

    after = sign_in(client)

    assert claims(after["access_token"])["sid"] != sid
    assert client.get("/api/me", headers=bearer(ended)).status_code == 401
    assert refresh(client, ended).status_code == 401
    assert client.get("/api/me", headers=bearer(after)).status_code == 200


def test_another_account_s_session_is_not_found(client, admin_headers):
    _, theirs = make_user(client, admin_headers, "someone-else")
    their_sid = claims(theirs["Authorization"].removeprefix("Bearer "))["sid"]
    mine = sign_in(client)

    refused = client.delete(f"/api/me/sessions/{their_sid}", headers=bearer(mine))

    assert refused.status_code == 404
    assert client.get("/api/me", headers=theirs).status_code == 200
    unknown = client.delete("/api/me/sessions/999999", headers=bearer(mine))
    assert unknown.status_code == 404


def test_an_expired_session_cannot_be_ended_twice(client, tmp_path):
    stale = sign_in(client)
    sid = claims(stale["access_token"])["sid"]
    mine = sign_in(client)
    age(tmp_path, sid, "refreshed_at", timedelta(days=15))

    assert (
        client.delete(f"/api/me/sessions/{sid}", headers=bearer(mine)).status_code
        == 404
    )


def test_changing_the_password_keeps_this_device_and_ends_the_others(client):
    phone = sign_in(client, device="Phone")
    laptop = sign_in(client, device="Laptop")

    changed = client.put(
        "/api/me/password",
        headers=bearer(laptop),
        json={"current_password": "admin-password", "new_password": "a-new-password"},
    )

    assert changed.status_code == 204
    assert client.get("/api/me", headers=bearer(laptop)).status_code == 200
    assert refresh(client, laptop).status_code == 200
    assert client.get("/api/me", headers=bearer(phone)).status_code == 401
    assert refresh(client, phone).status_code == 401


def test_an_admin_reset_ends_every_session_of_that_account(client, admin_headers):
    user, headers = make_user(client, admin_headers, "resettable")
    second = sign_in(client, username="resettable", password="user-password")

    reset = client.put(
        f"/api/users/{user['id']}/password",
        headers=admin_headers,
        json={"new_password": "chosen-by-the-admin"},
    )

    assert reset.status_code == 204
    assert client.get("/api/me", headers=headers).status_code == 401
    assert client.get("/api/me", headers=bearer(second)).status_code == 401
    # The admin's own session is another account's, and untouched.
    assert client.get("/api/me", headers=admin_headers).status_code == 200


# Refused by the check, not by the ORM warning that loading a None key raises,
# which "may raise an error in a future release".
@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
def test_tokens_from_before_sessions_are_refused(client):
    """Every device signs in once after the deploy that introduced sessions."""
    from config import get_settings

    settings = get_settings()
    now = int(datetime.now(UTC).timestamp())
    old = {"sub": "1", "ver": 0, "iat": now, "exp": now + 3600}
    access = pyjwt.encode({**old, "typ": "access"}, settings.signing_key, "HS256")
    refresh_token = pyjwt.encode(
        {**old, "typ": "refresh"}, settings.signing_key, "HS256"
    )

    assert (
        client.get("/api/me", headers={"Authorization": f"Bearer {access}"}).status_code
        == 401
    )
    assert (
        client.post("/api/refresh", json={"refresh_token": refresh_token}).status_code
        == 401
    )


def test_a_token_naming_someone_else_s_session_is_refused(client, admin_headers):
    """The session id is signed, and must also belong to the token's subject."""
    from config import get_settings

    _, theirs = make_user(client, admin_headers, "victim")
    their_sid = claims(theirs["Authorization"].removeprefix("Bearer "))["sid"]
    now = int(datetime.now(UTC).timestamp())
    forged = pyjwt.encode(
        {"sub": "1", "typ": "access", "sid": their_sid, "iat": now, "exp": now + 60},
        get_settings().signing_key,
        "HS256",
    )

    assert (
        client.get("/api/me", headers={"Authorization": f"Bearer {forged}"}).status_code
        == 401
    )


def test_signing_in_clears_away_sessions_that_have_expired(client, tmp_path):
    stale = sign_in(client)
    sid = claims(stale["access_token"])["sid"]
    age(tmp_path, sid, "refreshed_at", timedelta(days=20))

    sign_in(client)

    with sqlite3.connect(tmp_path / "test.db") as db:
        assert db.execute(
            "SELECT count(*) FROM login_sessions WHERE id = ?", (sid,)
        ).fetchone() == (0,)


def test_me_says_how_long_a_session_lasts(client, admin_headers):
    me = client.get("/api/me", headers=admin_headers).json()
    assert me["session_idle_seconds"] == 14 * 24 * 3600
    assert me["session_lifetime_seconds"] == 365 * 24 * 3600
