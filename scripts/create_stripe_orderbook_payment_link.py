#!/usr/bin/env python3
"""
Create or reuse the Stripe product, recurring price, and payment link for the
order book website without printing any secrets.

Defaults:
- Reads STRIPE_API_KEY from the existing OneChat migration env file.
- Creates a USD $99/month recurring product if it does not already exist.
- Creates a payment link with a hosted confirmation message unless a site URL
  is provided for redirect-based completion.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


DEFAULT_ENV_FILE = (
    "/Users/work/Desktop/OneChat/onechat-aws-migration/PRODUCTION_CREDENTIALS.env"
)
DEFAULT_STACK = "orderbook-website"
DEFAULT_KIND = "orderbook_api_access"
DEFAULT_NAME = "Poorly Depth Order Book API Access"
DEFAULT_AMOUNT = 9900
DEFAULT_CURRENCY = "usd"
DEFAULT_INTERVAL = "month"
DEFAULT_CONFIRMATION_MESSAGE = (
    "Payment received. API access and your dedicated server details will be sent "
    "to your email within a few hours."
)


def die(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(2)


def load_env_file(path: str) -> dict[str, str]:
    env: dict[str, str] = {}
    if not os.path.exists(path):
        return env

    with open(path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if not key:
                continue
            env[key] = value.strip().strip("'").strip('"')
    return env


def stripe_request(
    *,
    api_key: str,
    method: str,
    path: str,
    form_fields: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    url = f"https://api.stripe.com{path}"
    data: bytes | None = None
    headers = {
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "orderbook-website/create_stripe_orderbook_payment_link.py",
    }

    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    if form_fields is not None:
        data = urllib.parse.urlencode(form_fields, doseq=True).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8") if exc.fp else ""
        raise RuntimeError(f"Stripe API error {exc.code}: {body}") from exc
    except Exception as exc:
        raise RuntimeError(f"Stripe API request failed: {exc}") from exc

    try:
        payload = json.loads(body)
    except Exception as exc:
        raise RuntimeError(f"Stripe returned non-JSON response: {body[:2000]}") from exc

    if isinstance(payload, dict) and payload.get("error"):
        raise RuntimeError(f"Stripe API error: {payload['error']}")
    if not isinstance(payload, dict):
        raise RuntimeError(f"Stripe returned unexpected payload type: {type(payload)}")
    return payload


def stripe_get(*, api_key: str, path: str) -> dict[str, Any]:
    return stripe_request(api_key=api_key, method="GET", path=path)


def list_all(*, api_key: str, path: str, key: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    starting_after: str | None = None

    while True:
        params = {"limit": "100"}
        if starting_after:
            params["starting_after"] = starting_after
        payload = stripe_get(
            api_key=api_key,
            path=f"{path}?{urllib.parse.urlencode(params)}",
        )
        data = payload.get("data") or []
        if not isinstance(data, list):
            die(f"Unexpected Stripe response for {key}.")
        typed_items = [item for item in data if isinstance(item, dict)]
        items.extend(typed_items)
        if not payload.get("has_more") or not typed_items:
            break
        starting_after = str(typed_items[-1].get("id") or "")
        if not starting_after:
            break

    return items


def get_account_summary(*, api_key: str) -> dict[str, str]:
    account = stripe_get(api_key=api_key, path="/v1/account")
    return {
        "id": str(account.get("id") or ""),
        "email": str(account.get("email") or ""),
        "country": str(account.get("country") or ""),
    }


def matches_metadata(item: dict[str, Any], *, stack: str, kind: str) -> bool:
    metadata = item.get("metadata") or {}
    if not isinstance(metadata, dict):
        return False
    return str(metadata.get("stack") or "") == stack and str(metadata.get("kind") or "") == kind


def find_existing_product(
    *,
    api_key: str,
    stack: str,
    kind: str,
) -> dict[str, Any] | None:
    for product in list_all(api_key=api_key, path="/v1/products", key="products"):
        if matches_metadata(product, stack=stack, kind=kind):
            return product
    return None


def create_product(
    *,
    api_key: str,
    name: str,
    stack: str,
    kind: str,
) -> dict[str, Any]:
    return stripe_request(
        api_key=api_key,
        method="POST",
        path="/v1/products",
        idempotency_key=f"{stack}:{kind}:product",
        form_fields={
            "name": name,
            "metadata[stack]": stack,
            "metadata[kind]": kind,
        },
    )


def list_prices_for_product(*, api_key: str, product_id: str) -> list[dict[str, Any]]:
    path = "/v1/prices"
    params = urllib.parse.urlencode({"limit": "100", "product": product_id})
    payload = stripe_get(api_key=api_key, path=f"{path}?{params}")
    data = payload.get("data") or []
    if not isinstance(data, list):
        die("Unexpected Stripe price list payload.")
    return [item for item in data if isinstance(item, dict)]


def find_matching_price(
    *,
    prices: list[dict[str, Any]],
    unit_amount: int,
    currency: str,
    interval: str,
) -> dict[str, Any] | None:
    for price in prices:
        recurring = price.get("recurring") or {}
        if not isinstance(recurring, dict):
            continue
        if str(price.get("currency") or "").lower() != currency:
            continue
        if int(price.get("unit_amount") or 0) != unit_amount:
            continue
        if str(recurring.get("interval") or "") != interval:
            continue
        if int(recurring.get("interval_count") or 0) != 1:
            continue
        if price.get("active") is False:
            continue
        return price
    return None


def create_price(
    *,
    api_key: str,
    product_id: str,
    stack: str,
    kind: str,
    unit_amount: int,
    currency: str,
    interval: str,
) -> dict[str, Any]:
    return stripe_request(
        api_key=api_key,
        method="POST",
        path="/v1/prices",
        idempotency_key=f"{stack}:{kind}:price:{currency}:{unit_amount}:{interval}",
        form_fields={
            "product": product_id,
            "currency": currency,
            "unit_amount": str(unit_amount),
            "recurring[interval]": interval,
            "metadata[stack]": stack,
            "metadata[kind]": kind,
        },
    )


def set_default_price(*, api_key: str, product_id: str, price_id: str) -> dict[str, Any]:
    return stripe_request(
        api_key=api_key,
        method="POST",
        path=f"/v1/products/{urllib.parse.quote(product_id)}",
        form_fields={"default_price": price_id},
    )


def find_existing_payment_link(
    *,
    api_key: str,
    stack: str,
    kind: str,
) -> dict[str, Any] | None:
    for payment_link in list_all(
        api_key=api_key,
        path="/v1/payment_links",
        key="payment_links",
    ):
        if payment_link.get("active") is False:
            continue
        if matches_metadata(payment_link, stack=stack, kind=kind):
            return payment_link
    return None


def create_payment_link(
    *,
    api_key: str,
    stack: str,
    kind: str,
    price_id: str,
    confirmation_message: str,
    site_url: str | None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": "1",
        "metadata[stack]": stack,
        "metadata[kind]": kind,
        "custom_text[submit][message]": (
            "API access will be delivered to your email after payment."
        ),
    }

    if site_url:
        success_url = f"{site_url.rstrip('/')}/success.html"
        fields["after_completion[type]"] = "redirect"
        fields["after_completion[redirect][url]"] = success_url
    else:
        fields["after_completion[type]"] = "hosted_confirmation"
        fields["after_completion[hosted_confirmation][custom_message]"] = confirmation_message

    return stripe_request(
        api_key=api_key,
        method="POST",
        path="/v1/payment_links",
        idempotency_key=f"{stack}:{kind}:payment_link:{price_id}:{site_url or 'hosted'}",
        form_fields=fields,
    )


def ensure_price(
    *,
    api_key: str,
    product: dict[str, Any],
    stack: str,
    kind: str,
    unit_amount: int,
    currency: str,
    interval: str,
) -> dict[str, Any]:
    product_id = str(product.get("id") or "")
    if not product_id:
        die("Product is missing an id.")

    prices = list_prices_for_product(api_key=api_key, product_id=product_id)
    matching_price = find_matching_price(
        prices=prices,
        unit_amount=unit_amount,
        currency=currency,
        interval=interval,
    )
    if matching_price:
        return matching_price

    price = create_price(
        api_key=api_key,
        product_id=product_id,
        stack=stack,
        kind=kind,
        unit_amount=unit_amount,
        currency=currency,
        interval=interval,
    )
    price_id = str(price.get("id") or "")
    if not price_id:
        die("Stripe did not return a price id.")
    set_default_price(api_key=api_key, product_id=product_id, price_id=price_id)
    return price


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create or reuse the Stripe order book product, price, and payment link."
    )
    parser.add_argument("--env-file", default=DEFAULT_ENV_FILE)
    parser.add_argument("--site-url", default="", help="Optional deployed site URL for redirect-based success.")
    parser.add_argument("--stack", default=DEFAULT_STACK)
    parser.add_argument("--kind", default=DEFAULT_KIND)
    parser.add_argument("--name", default=DEFAULT_NAME)
    parser.add_argument("--amount", type=int, default=DEFAULT_AMOUNT)
    parser.add_argument("--currency", default=DEFAULT_CURRENCY)
    parser.add_argument("--interval", default=DEFAULT_INTERVAL)
    parser.add_argument("--confirmation-message", default=DEFAULT_CONFIRMATION_MESSAGE)
    args = parser.parse_args()

    env = load_env_file(args.env_file)
    api_key = os.getenv("STRIPE_API_KEY", "").strip() or env.get("STRIPE_API_KEY", "").strip()
    if not api_key:
        die("Missing STRIPE_API_KEY. Set it in the environment or provide an env file.")
    if not api_key.startswith("sk_"):
        die("STRIPE_API_KEY does not look like a Stripe secret key.")

    account = get_account_summary(api_key=api_key)
    print("Stripe target account:")
    print(f"- id: {account['id']}")
    if account["email"]:
        print(f"- email: {account['email']}")
    if account["country"]:
        print(f"- country: {account['country']}")

    product = find_existing_product(api_key=api_key, stack=args.stack, kind=args.kind)
    if product is None:
        product = create_product(
            api_key=api_key,
            name=args.name,
            stack=args.stack,
            kind=args.kind,
        )
        print(f"Created product: {product.get('id')}")
    else:
        print(f"Reusing product: {product.get('id')}")

    price = ensure_price(
        api_key=api_key,
        product=product,
        stack=args.stack,
        kind=args.kind,
        unit_amount=args.amount,
        currency=args.currency.lower(),
        interval=args.interval,
    )
    print(f"Using price: {price.get('id')}")

    payment_link = find_existing_payment_link(
        api_key=api_key,
        stack=args.stack,
        kind=args.kind,
    )
    if payment_link is None:
        payment_link = create_payment_link(
            api_key=api_key,
            stack=args.stack,
            kind=args.kind,
            price_id=str(price.get("id") or ""),
            confirmation_message=args.confirmation_message,
            site_url=(args.site_url or "").strip() or None,
        )
        print(f"Created payment link: {payment_link.get('id')}")
    else:
        print(f"Reusing payment link: {payment_link.get('id')}")

    url = str(payment_link.get("url") or "").strip()
    if not url:
        die("Stripe did not return a payment link URL.")

    print(f"Payment link URL: {url}")
    if args.site_url:
        print(f"Configured success URL: {args.site_url.rstrip('/')}/success.html")
    else:
        print("Configured completion mode: hosted Stripe confirmation message")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
