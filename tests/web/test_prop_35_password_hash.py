# Feature: fairflow-irrigation-fairness, Property 35: Password hashes verify only the original password
"""Property test for fairflow.web.auth.hash_password / verify_password.

**Validates: Requirements 16.4, 16.5, 16.6**
"""
from __future__ import annotations

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from fairflow.web.auth import hash_password, verify_password

# Passwords of any Unicode text, including non-ASCII characters.
passwords = st.text(min_size=1, max_size=64)

# The "encoding does not contain p" check only runs for passwords of at least
# this many characters. The encoding is "scrypt$N$r$p$<b64 salt>$<b64 hash>",
# so a 1-2 character password (for example "a" or "16") can appear in it by
# chance without anything leaking. At 8+ characters a chance match in the
# ~100 random base64 characters is negligible.
MIN_LEN_FOR_CONTAINMENT_CHECK = 8


# Each example runs scrypt (n=2**14) four times: two hashes and two
# verifications, about 50-100 ms each. The shared "fairflow" profile asks for
# 200 examples; this test lowers it to exactly 100, the minimum allowed by
# Req 12.5, to keep the run time bounded. Other profile settings
# (deadline=None, print_blob=True) are inherited.
@settings(max_examples=100)
@given(p=passwords, q=passwords)
def test_password_hash_verifies_only_original_password(p: str, q: str) -> None:
    assume(p != q)

    encoded = hash_password(p)

    # Req 16.4: the original password verifies.
    assert verify_password(p, encoded) is True
    # Req 16.5: a different password does not.
    assert verify_password(q, encoded) is False

    # Req 16.6: the stored encoding never contains the password itself.
    if len(p) >= MIN_LEN_FOR_CONTAINMENT_CHECK:
        assert p not in encoded
        assert p.encode("utf-8").hex() not in encoded

    # Req 16.6: hashes are salted, so hashing p again gives a new encoding.
    assert hash_password(p) != encoded
