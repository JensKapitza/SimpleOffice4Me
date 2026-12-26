"""Present a bank retrieval report using current local account labels only."""
from collections import Counter

from flask import make_response, render_template

from .finance_web_response import (finance_access_denied_response, finance_session_is_current,
                                   private_finance_response)


def label_own_report_accounts(result, own_accounts):
    own = {account['account_id']: account for account in own_accounts if account.get('active', True)}

    def label(account):
        return ' · '.join(part for part in (account['name'], account.get('institution')) if part)

    names = Counter(label(account) for account in own.values())
    used = set(names)
    labels = {}
    for identifier, account in sorted(own.items()):
        name = label(account)
        if names[name] == 1:
            labels[identifier] = name
            continue
        for width in range(8, max(8, len(identifier)) + 1):
            candidate = f'{name} · {identifier[-width:]}'
            if candidate not in used:
                break
        else:
            candidate = f'{name} · {identifier}'
            number = 2
            while candidate in used:
                candidate = f'{name} · {identifier} · {number}'
                number += 1
        used.add(candidate)
        labels[identifier] = candidate
    completed_ids = result['previously_synced_account_ids']
    if any(identifier not in own for identifier in completed_ids):
        return None
    report = []
    for row in result['accounts']:
        identifier = row['account_id']
        if identifier not in own:
            return None
        report.append({**row, 'display_account': labels[identifier]})
    return {**result, 'accounts': report,
            'previously_synced_accounts': [labels[identifier] for identifier in completed_ids]}


def sync_report_response(result, store, actor):
    def current_report():
        report = label_own_report_accounts(result, store.accounts(actor))
        if report is None:
            return None
        try:
            connection = store.bank_connection(result['connection_id'], actor)
            mappings = store.bank_account_mappings(result['connection_id'], actor)
        except ValueError:
            return None
        if str(connection.get('status', '')).casefold() == 'disabled':
            return None
        by_remote = {item['remote_account_id']: item['account_id'] for item in mappings}
        if any('remote_account_id' in row and by_remote.get(row['remote_account_id']) != row['account_id']
               for row in result['accounts']):
            return None
        if any(identifier not in by_remote.values() for identifier in result['previously_synced_account_ids']):
            return None
        return report, tuple(sorted(by_remote.items()))

    if not finance_session_is_current():
        return finance_access_denied_response()
    snapshot = current_report()
    report = snapshot[0] if snapshot is not None else None
    response = make_response(render_template('finance/sync_report.html', result=report),
                             200 if report is not None else 409)
    if not finance_session_is_current():
        return finance_access_denied_response()
    if snapshot is not None and current_report() != snapshot:
        response = make_response(render_template('finance/sync_report.html', result=None), 409)
    if not finance_session_is_current():
        return finance_access_denied_response()
    return private_finance_response(response)
