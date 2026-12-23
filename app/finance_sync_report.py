"""Present a bank retrieval report using current local account labels only."""
from collections import Counter

from flask import make_response, render_template

from .finance_web_response import (finance_access_denied_response, finance_session_is_current,
                                   private_finance_response)


def label_own_report_accounts(result, own_accounts):
    own = {account["account_id"]: account for account in own_accounts}

    def label(account):
        return " · ".join(part for part in (account["name"], account.get("institution")) if part)

    names = Counter(label(account) for account in own.values())
    def current_label(identifier):
        account = own[identifier]
        name = label(account)
        # Disambiguate only the labels visible to this actor.
        return f"{name} · {identifier}" if names[name] > 1 else name

    completed_ids = result["previously_synced_account_ids"]
    if any(identifier not in own for identifier in completed_ids):
        return None
    report = []
    for row in result["accounts"]:
        identifier = row["account_id"]
        account = own.get(identifier)
        if account is None:
            # Do not present an incomplete report as if the totals still matched.
            return None
        report.append({**row, "display_account": current_label(identifier)})
    return {**result, "accounts": report,
            "previously_synced_accounts": [current_label(identifier) for identifier in completed_ids]}


def sync_report_response(result, store, actor):
    if not finance_session_is_current():
        return finance_access_denied_response()
    report = label_own_report_accounts(result, store.accounts(actor))
    return private_finance_response(make_response(
        render_template("finance/sync_report.html", result=report), 200 if report is not None else 409))
