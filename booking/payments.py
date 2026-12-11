"""Fake payment gateway.

A real integration (Stripe, Paymob, HyperPay) would sit behind the same
function. Test tokens follow the usual sandbox convention.
"""
import uuid
from dataclasses import dataclass


class PaymentDeclined(Exception):
    pass


@dataclass
class Charge:
    reference: str
    amount_cents: int


def charge(token: str, amount_cents: int, idempotency_key: str) -> Charge:
    if token == "tok_decline":
        raise PaymentDeclined("card_declined")
    if token != "tok_visa":
        raise PaymentDeclined("invalid_token")
    # Real gateways accept an idempotency key too, so a retried charge after
    # a timeout never bills the card twice.
    ref = "ch_" + uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key).hex[:20]
    return Charge(reference=ref, amount_cents=amount_cents)
