#!/usr/bin/env python3
"""Lembrete de fim de tarde para cada vendedor (Visitas em Campo).

Corre no GitHub Actions de segunda a sexta às 16:30 (Maputo). Para cada vendedor com email (campo "Email" em
Vendedores > Editar), envia só se houver algo a dizer:
  - clientes da agenda de hoje (ou do plano confirmado) ainda por visitar;
  - seguimentos ("a acompanhar" com data) que vencem hoje ou estão atrasados;
  - encomendas alteradas pela gestão desde o último lembrete.
Variáveis: BOT_EMAIL, BOT_PASSWORD, GMAIL_USER, GMAIL_APP_PASSWORD; opcionais DRY_RUN=1, FORCE=1 (ignora fim de semana e repetição no mesmo dia).
"""
import os, re, sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import send_orders as so

CAT = so.CAT
FORCE = os.environ.get('FORCE', '').strip() not in ('', '0', 'false')


def local_date(iso):
    try:
        return datetime.fromisoformat(str(iso).replace('Z', '+00:00')).astimezone(CAT).date()
    except Exception:
        return None


def dm(d):
    return d.strftime('%d/%m')


def main():
    now = datetime.now(timezone.utc)
    today = now.astimezone(CAT).date()
    if today.weekday() >= 5 and not FORCE:
        print('Fim de semana. Nada a fazer.'); return
    token = so.sign_in()
    st = so.get_doc('settings/ordersMail', token) or {}
    if st.get('enabled') is False or st.get('remindersEnabled') is False:
        print('Envio automático desligado na app. Nada a fazer.'); return
    if st.get('remindersFor') == today.isoformat() and not FORCE:
        print('Os lembretes de hoje já foram enviados.'); return
    since = str(st.get('remindersAt') or '')
    vendors = [v for v in so.query(token, 'vendors', fields=['name', 'email']) if v.get('name') and re.match(r'^[^\s@]+@[^\s@]+\.[^\s@]+$', str(v.get('email') or ''))]
    if not vendors:
        print('Nenhum vendedor tem email definido (Vendedores > Editar).'); return
    clients = {c['id']: c for c in so.query(token, 'clients', fields=['name', 'inactive', 'vendorId'])}
    allv = so.query(token, 'visits', fields=['vendorId', 'clientId', 'clientName', 'timestamp', 'status', 'followUpDate', 'orderItems',
                                             'delivery', 'orderOnly', 'orderEditedBy', 'orderEditedAt'])
    for v in allv:
        v['_d'] = local_date(v.get('timestamp'))
    visits = [v for v in allv if not v.get('orderOnly')]
    sent = 0
    for V in vendors:
        vid = V['id']
        ag = so.get_doc(f'agendas/{vid}_{today.isoformat()}', token) or {}
        ids = list(ag.get('clientIds') or [])
        if not ids:
            plan = so.get_doc(f"plans/{vid}_{today.strftime('%Y-%m')}", token) or {}
            if plan.get('status') == 'confirmed':
                ids = list(((plan.get('days') or {}).get(today.isoformat())) or [])
        done = {v.get('clientId') for v in visits if v.get('vendorId') == vid and v['_d'] == today}
        pending = [c for c in ids if c not in done and c in clients and clients[c].get('inactive') is not True]
        last = {}
        for v in visits:
            c = v.get('clientId')
            if c and (c not in last or str(v.get('timestamp')) > str(last[c].get('timestamp'))):
                last[c] = v
        fu = []
        for c, v in last.items():
            if v.get('vendorId') == vid and v.get('status') == 'acompanhar' and v.get('followUpDate') and v['followUpDate'] <= today.isoformat() \
                    and c in clients and clients[c].get('inactive') is not True:
                fu.append((v['followUpDate'], v.get('clientName') or clients[c].get('name', '?')))
        fu.sort()
        changed = [v for v in allv if v.get('vendorId') == vid and v.get('orderEditedBy') and v.get('orderEditedBy') != V['name']
                   and str(v.get('orderEditedAt') or '') > since and (v.get('orderItems') or [])]
        if not pending and not fu and not changed:
            print(f"{V['name']}: nada a lembrar."); continue
        L = [f"Olá, {V['name'].split()[0]}.", '']
        if pending:
            L.append(f"Tem {len(pending)} cliente(s) da agenda de hoje por visitar:")
            L += [f"  - {clients[c].get('name', '?')}" for c in pending[:12]]
            if len(pending) > 12:
                L.append(f"  … e mais {len(pending) - 12}")
            L.append('')
        if fu:
            L.append(f"Seguimentos para fazer ({len(fu)}):")
            L += [f"  - {n} (data {fd[8:10]}/{fd[5:7]})" for fd, n in fu[:10]]
            L.append('')
        if changed:
            L.append(f"A gestão alterou {len(changed)} encomenda(s) sua(s) desde o último aviso:")
            L += [f"  - {v.get('clientName', '?')} (por {v.get('orderEditedBy')})" for v in changed[:10]]
            L.append('')
        L.append('Abra a app Visitas em Campo para ver os detalhes.')
        subject = f"Visitas em Campo — lembrete de {dm(today)}"
        print('Para:', V['email'], '\n' + subject + '\n' + '\n'.join(L) + '\n')
        if not so.DRY:
            so.send_mail([V['email']], subject, '\n'.join(L)); sent += 1
    if not so.DRY:
        so.patch_state(token, {'remindersFor': today.isoformat(), 'remindersAt': now.strftime('%Y-%m-%dT%H:%M:%S.000Z')})
    print(f'Concluído ({sent} email(s)).' if not so.DRY else '(DRY_RUN: nada enviado)')


if __name__ == '__main__':
    main()
