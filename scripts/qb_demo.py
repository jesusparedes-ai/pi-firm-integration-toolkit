"""Try the QuickBooks client against your sandbox company.

uv run python scripts/qb_demo.py                      # list customers and invoices
uv run python scripts/qb_demo.py --create "Jane Doe"  # also create a customer
"""

from __future__ import annotations

import argparse
import sys

from pi_toolkit.quickbooks.client import QuickBooksError, build_client
from pi_toolkit.quickbooks.oauth import OAuthError


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--create", metavar="NAME", help="create a customer with this name")
    parser.add_argument("--email", help="email for the new customer")
    args = parser.parse_args()

    client = build_client()
    try:
        print("Customers:")
        for c in client.list_customers(limit=5):
            print(f"  #{c['id']:>4}  {c['display_name']:<35} balance {c['balance']}")

        print("\nLatest invoices:")
        for i in client.list_invoices(limit=5):
            print(
                f"  #{i['doc_number'] or i['id']:>6}  {i['customer'] or '-':<30} "
                f"total {i['total']:>9}  balance {i['balance']:>9}  due {i['due_date']}"
            )

        if args.create:
            created = client.create_customer(args.create, email=args.email)
            print(f"\nCreated customer #{created['id']}: {created['display_name']}")
    except (QuickBooksError, OAuthError) as e:
        print(f"Error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
