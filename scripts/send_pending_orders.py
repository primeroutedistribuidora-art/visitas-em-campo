#!/usr/bin/env python3
"""Lembrete diário de encomendas por entregar (Visitas em Campo).

Corre no GitHub Actions de segunda a sábado às 08:00 (Maputo). Envia:
  - aos gestores de encomendas (emails em "Email de destino" das encomendas e emails dos utilizadores de
    Gestão de encomendas): a lista de TODAS as encomendas por entregar, por vendedor;
  - a cada vendedor com email (Vendedores > Editar): só as suas encomendas por entregar.
Só envia se houver encomendas por entregar. Encomendas com mais de 60 dias não entram.
Variáveis: BOT_EMAIL, BOT_PASSWORD, GMAIL_USER, GMAIL_APP_PASSWORD; opcionais DRY_RUN=1, FORCE=1 (ignora domingo e repetição no mesmo dia).
"""
import os, re, sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import send_orders as so

CAT = so.CAT
FORCE = os.environ.get('FORCE', '').strip() not in ('', '0', 'false')
WINDOW = 60          # dias
RISK = 7             # dias: acima disto a encomenda é destacada
EMAIL = re.compile(r'^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]{2,}$')
UNIT = {'caixas': 'cx.', 'unidades': 'un.', 'volume': 'vol.', 'embalagem': 'emb.'}


def local_date(iso):
    try:
        return datetime.fromisoformat(str(iso).replace('Z', '+00:00')).astimezone(CAT).date()
    except Exception:
        return None


def emails_of(text):
    return [e.strip().lower() for e in re.split(r'[,;\s]+', str(text or '')) if EMAIL.match(e.strip())]


def age_text(days):
    return 'hoje' if days <= 0 else ('há 1 dia' if days == 1 else f'há {days} dias')


def items_text(v):
    out = []
    for o in v.get('orderItems') or []:
        out.append(f"{so.fmt_qty(so.num(o.get('quantity'))).replace('.', ',')} {UNIT.get(o.get('unit') or 'caixas', 'cx.')} {o.get('product', '?')}")
    return '; '.join(out)


def line(v, today):
    d = local_date(v.get('timestamp'))
    days = (today - d).days if d else 0
    tag = ' [sem visita]' if v.get('orderOnly') else ''
    att = (v.get('deliveryAttempts') or [])[-1:]
    extra = f" · última tentativa: {att[0].get('reason') or att[0].get('note') or 'falhada'}" if att else ''
    mark = '! ' if days > RISK else '- '
    return f"{mark}{v.get('clientName') or '?'}{tag} — {items_text(v)} ({age_text(days)}){extra}", days


def block(orders, today):
    L, risk = [], 0
    for v in orders:
        t, days = line(v, today)
        risk += days > RISK
        L.append(t)
    return L, risk


def main():
    now = datetime.now(timezone.utc)
    today = now.astimezone(CAT).date()
    if today.weekday() == 6 and not FORCE:
        print('Domingo. Nada a fazer.'); return
    token = so.sign_in()
    st = so.get_doc('settings/ordersMail', token) or {}
    if st.get('enabled') is False or st.get('pendingEnabled') is False:
        print('Lembrete de entregas desligado na app. Nada a fazer.'); return
    if st.get('pendingFor') == today.isoformat() and not FORCE:
        print('O lembrete de hoje já foi enviado.'); return

    since = (now - timedelta(days=WINDOW)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    allv = so.query(token, 'visits', where={'fieldFilter': {'field': {'fieldPath': 'timestamp'}, 'op': 'GREATER_THAN_OR_EQUAL', 'value': {'stringValue': since}}},
                    fields=['vendorId', 'clientId', 'clientName', 'timestamp', 'orderItems', 'delivery', 'orderOnly', 'deliveryAttempts'], order='timestamp')
    pend = [v for v in allv if (v.get('orderItems') or []) and not ((v.get('delivery') or {}).get('status') == 'entregue')]
    if not pend:
        print('Sem encomendas por entregar. Nada enviado.')
        if not so.DRY:
            so.patch_state(token, {'pendingFor': today.isoformat(), 'pendingCount': 0})
        return
    vendors = {v['id']: v for v in so.query(token, 'vendors', fields=['name', 'email'])}
    by_vendor = {}
    for v in pend:
        by_vendor.setdefault(v.get('vendorId') or '', []).append(v)
    for l in by_vendor.values():
        l.sort(key=lambda v: str(v.get('timestamp')))        # mais antigas primeiro

    d_mm = today.strftime('%d/%m')
    sent = 0
    # --- gestores de encomendas ---
    ro = so.get_doc('settings/orders', token) or {}
    to = []
    for e in emails_of(ro.get('email')) + emails_of(st.get('pendingTo')):
        if e not in to:
            to.append(e)
    if not to:
        to = emails_of(os.environ.get('DEFAULT_RECIPIENTS', 'anuar.matavele@primeroute-mz.com'))
    L = ['Olá,', '']
    total_risk = 0
    sections = []
    for vid, orders in sorted(by_vendor.items(), key=lambda kv: -len(kv[1])):
        name = (vendors.get(vid) or {}).get('name') or 'Vendedor'
        lines, risk = block(orders, today)
        total_risk += risk
        sec = [f"{name} ({len(orders)})"] + [' ' + x for x in lines[:15]]
        if len(lines) > 15:
            sec.append(f" … e mais {len(lines) - 15}")
        sections.append('\n'.join(sec))
    L.append(f"Há {len(pend)} encomenda(s) por entregar" + (f", {total_risk} há mais de {RISK} dias (marcadas com !)." if total_risk else '.'))
    L.append('')
    L.append('\n\n'.join(sections))
    L += ['', 'Abra a app Visitas em Campo > Encomendas para ver os detalhes e confirmar as entregas.']
    subject = f"Visitas em Campo — {len(pend)} encomenda(s) por entregar ({d_mm})"
    print('Para (gestão):', ', '.join(to), '\n' + subject + '\n' + '\n'.join(L) + '\n')
    if not so.DRY:
        so.send_mail(to, subject, '\n'.join(L)); sent += 1

    # --- vendedores ---
    for vid, orders in by_vendor.items():
        V = vendors.get(vid) or {}
        if not EMAIL.match(str(V.get('email') or '')):
            continue
        lines, risk = block(orders, today)
        M = [f"Olá, {str(V.get('name') or '').split(' ')[0]}.", '',
             f"Tem {len(orders)} encomenda(s) sua(s) ainda por entregar" + (f", {risk} há mais de {RISK} dias (marcadas com !)." if risk else '.'), '']
        M += lines[:20]
        if len(lines) > 20:
            M.append(f"… e mais {len(lines) - 20}")
        M += ['', 'Se algum cliente já recebeu, peça à Gestão de encomendas para confirmar a entrega. Veja o estado na app Visitas em Campo > Encomendas.']
        subject = f"Visitas em Campo — {len(orders)} encomenda(s) sua(s) por entregar ({d_mm})"
        print('Para:', V['email'], '\n' + subject + '\n' + '\n'.join(M) + '\n')
        if not so.DRY:
            so.send_mail([V['email']], subject, '\n'.join(M)); sent += 1

    if not so.DRY:
        so.patch_state(token, {'pendingFor': today.isoformat(), 'pendingAt': now.strftime('%Y-%m-%dT%H:%M:%S.000Z'), 'pendingCount': len(pend)})
    print(f'Concluído ({sent} email(s)).' if not so.DRY else '(DRY_RUN: nada enviado)')


if __name__ == '__main__':
    main()
