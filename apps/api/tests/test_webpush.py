"""Web Push encryption against the worked example in RFC 8291 (appendix A), and what a browser may register."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from app.nudges import webpush

UA = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
AUTH = "BTBZMqHH6r4Tts7J_aSIgg"


def test_rfc_8291_example():
    sender = ec.derive_private_key(int.from_bytes(webpush.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    out = webpush.encrypt_for(b"When I grow up, I want to be a watermelon", UA, AUTH, salt=webpush.unb64("DGv6ra1nlYgDCS1FRnbzlw"), sender=sender)
    assert webpush.b64(out) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
        "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


@pytest.mark.parametrize("endpoint,key,auth", [
    ("http://push.example.com/x", UA, AUTH), ("https://127.0.0.1/x", UA, AUTH), ("https://1.1.1.1/x", "nope", AUTH), ("https://1.1.1.1/x", UA, "AAAA"),
])  # fmt: skip
async def test_bad_subscriptions_are_refused(endpoint, key, auth):
    with pytest.raises(ValueError):
        await webpush.subscribe(None, "u", "s", endpoint, key, auth, False)
