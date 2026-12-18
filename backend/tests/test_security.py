import pytest


def test_verify_password_checks_a_dummy_hash_for_a_missing_account():
    """A `None` hash goes through a full Argon2 verify, not a fast return."""
    from security import verify_password

    assert verify_password("anything", None) is False


def test_login_throttle_locks_after_max_attempts():
    from datetime import timedelta

    from security import LoginLocked, LoginThrottle

    throttle = LoginThrottle(max_attempts=3, window=timedelta(minutes=15))
    throttle.check("alice")
    for _ in range(3):
        throttle.record_failure("alice")
    with pytest.raises(LoginLocked):
        throttle.check("alice")


def test_login_throttle_is_keyed_per_username():
    from datetime import timedelta

    from security import LoginThrottle

    throttle = LoginThrottle(max_attempts=1, window=timedelta(minutes=15))
    throttle.record_failure("alice")
    throttle.check("bob")  # does not raise


def test_login_throttle_forgets_failures_after_the_window(monkeypatch):
    from datetime import timedelta

    from security import LoginThrottle

    now = [0.0]
    throttle = LoginThrottle(
        max_attempts=1, window=timedelta(seconds=10), clock=lambda: now[0]
    )
    throttle.record_failure("alice")
    now[0] = 11.0
    throttle.check("alice")  # does not raise: the failure aged out


def test_login_throttle_clear_forgets_recorded_failures():
    from datetime import timedelta

    from security import LoginThrottle

    throttle = LoginThrottle(max_attempts=1, window=timedelta(minutes=15))
    throttle.record_failure("alice")
    throttle.clear("alice")
    throttle.check("alice")  # does not raise


def test_a_locked_username_is_told_when_its_oldest_failure_ages_out():
    from datetime import timedelta

    from security import LoginLocked, LoginThrottle

    now = [0.0]
    throttle = LoginThrottle(
        max_attempts=2, window=timedelta(minutes=15), clock=lambda: now[0]
    )
    throttle.record_failure("alice")
    now[0] = 300.0
    throttle.record_failure("alice")
    now[0] = 360.0
    with pytest.raises(LoginLocked) as raised:
        throttle.check("alice")
    # The first failure was at 0 and counts until 900, so 540 seconds are left —
    # not 840, which is what reading the newest failure would say.
    assert raised.value.retry_after == pytest.approx(540.0)


def test_the_wait_is_said_in_whole_minutes_rounded_up():
    from security import lockout_message

    assert lockout_message(540.0) == "Too many attempts. Try again in about 9 minutes."
    assert lockout_message(541.0) == "Too many attempts. Try again in about 10 minutes."
    assert lockout_message(20.0) == "Too many attempts. Try again in about a minute."
    assert lockout_message(60.0) == "Too many attempts. Try again in about a minute."


def test_no_more_than_a_few_passwords_are_hashed_at_once(monkeypatch):
    """Each Argon2 hash fills 64 MiB, so a burst of logins queues for it."""
    import threading
    import time

    import security

    running = 0
    peak = 0
    lock = threading.Lock()

    class SlowContext:
        """Stands in for the hasher and counts how many run together."""

        def _work(self):
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.05)
            with lock:
                running -= 1

        def hash(self, secret):
            self._work()
            return "hashed"

        def verify(self, secret, stored):
            self._work()
            return False

    monkeypatch.setattr(security, "_pwd_context", SlowContext())
    workers = [
        threading.Thread(target=security.verify_password, args=("guess", None))
        for _ in range(6)
    ] + [
        threading.Thread(target=security.hash_password, args=("new",)) for _ in range(6)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    assert 1 <= peak <= security.HASH_SLOTS
