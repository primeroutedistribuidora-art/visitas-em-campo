#!/usr/bin/env python3
"""Aviso por email aos vendedores quando o gestor valida ou rejeita um pagamento de divida (Visitas em Campo).

Corre no GitHub Actions de 30 em 30 minutos, de segunda a sabado (07:00-19:00 em Maputo). Cada vendedor com email
(Vendedores > Editar) recebe UM email com os pagamentos validados/rejeitados desde a ultima execucao.
Estado guardado em settings/ordersMail.payNoticeAt (so o robo escreve la). Na primeira execucao so marca o ponto de partida.
Variaveis: BOT_EMAIL, BOT_PASSWORD, GMAIL_USER, GMAIL_APP_PASSWORD; opcionais DRY_RUN=1, FORCE=1 (ignora a hora/dia e usa SINCE_HOURS).
"""
import os, re, sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import send_orders as so

CAT = so.CAT
FORCE = os.environ.get('FORCE', '').strip() not in ('', '0', 'false')
EMAIL = re.compile(r'^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]{2,}$')
METHOD = {'transferencia': 'transferência', 'mpesa': 'M-Pesa', 'emola': 'e-Mola', 'deposito': 'depósito', 'numerario': 'numerário', 'outro': 'outro'}


def mt(x):
    try:
        return f"{float(x):,.2f}".replace(',', ' ').replace('.', ',') + ' MT'
    except Exception:
        return '? MT'


def dm(iso):
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', str(iso or ''))
    return f"{m.group(3)}/{m.group(2)}" if m else ''


def line(p):
    how = METHOD.get(p.get('method'), p.get('method') or '')
    when = dm(p.get('paidOn'))
    base = f"{p.get('clientName') or '?'} — {mt(p.get('amount'))} ({how}{', ' + when if when else ''})"
    if p.get('status') == 'validado':
        va = p.get('validatedAmount')
        extra = f" — validado {mt(va)}" if va is not None and abs(float(va) - float(p.get('amount') or 0)) > 0.005 else ''
        by_mgr = p.get('validatedBy') and p.get('validatedBy') == p.get('createdBy')
        return f"✓ {base}{extra}" + (' [registado pela gestão]' if by_mgr else '')
    return f"✗ {base} — REJEITADO. Motivo: {p.get('rejectReason') or 'não indicado'}"


def main():
    now = datetime.now(timezone.utc)
    local = now.astimezone(CAT)
    if not FORCE and (local.weekday() == 6 or local.hour < 7 or local.hour >= 19):
        print('Fora do horário (seg-sáb, 07:00-19:00 Maputo). Nada a fazer.'); return
    token = so.sign_in()
    st = so.get_doc('settings/ordersMail', token) or {}
    if st.get('payNoticeEnabled') is False:
        print('Aviso de pagamentos desligado. Nada a fazer.'); return
    stamp = now.strftime('%Y-%m-%dT%H:%M:%S.000Z')
    since = st.get('payNoticeAt')
    if not since:
        if FORCE:
            since = (now - timedelta(hours=int(os.environ.get('SINCE_HOURS', '24') or 24))).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        else:
            print('Primeira execução: ponto de partida marcado, sem envios.')
            if not so.DRY:
                so.patch_state(token, {'payNoticeAt': stamp})
            return
    rows = so.query(token, 'payments', where={'fieldFilter': {'field': {'fieldPath': 'validatedAt'}, 'op': 'GREATER_THAN', 'value': {'stringValue': since}}},
                    fields=['vendorId', 'vendorName', 'clientName', 'amount', 'validatedAmount', 'method', 'paidOn', 'status', 'rejectReason', 'validatedAt', 'validatedBy', 'createdBy'], order='validatedAt')
    rows = [p for p in rows if p.get('status') in ('validado', 'rejeitado')]
    if not rows:
        print('Sem pagamentos novos validados/rejeitados.')
        if not so.DRY:
            so.patch_state(token, {'payNoticeAt': stamp})
        return
    vendors = {v['id']: v for v in so.query(token, 'vendors', fields=['name', 'email'])}
    by_v = {}
    for p in rows:
        by_v.setdefault(p.get('vendorId') or '', []).append(p)
    sent = 0
    for vid, lst in by_v.items():
        V = vendors.get(vid) or {}
        if not EMAIL.match(str(V.get('email') or '')):
            print(f"Sem email para {V.get('name') or vid}: {len(lst)} aviso(s) não enviado(s).")
            continue
        lst.sort(key=lambda p: str(p.get('validatedAt')))
        ok = sum(1 for p in lst if p.get('status') == 'validado'); bad = len(lst) - ok
        head = []
        if ok: head.append(f"{ok} validado(s)")
        if bad: head.append(f"{bad} rejeitado(s)")
        M = [f"Olá, {str(V.get('name') or '').split(' ')[0]}.", '', 'Atualização dos seus pagamentos de clientes: ' + ' e '.join(head) + '.', '']
        M += [line(p) for p in lst]
        if bad:
            M += ['', 'Para os rejeitados, lance de novo na app (Dívidas > Lançar pagamento) com o comprovativo correto.']
        M += ['', 'Veja o saldo atualizado dos seus clientes na app Visitas em Campo > Dívidas.']
        subject = f"Visitas em Campo — pagamentos: {' e '.join(head)}"
        print('Para:', V['email'], '\n' + subject + '\n' + '\n'.join(M) + '\n')
        if not so.DRY:
            so.send_mail([V['email']], subject, '\n'.join(M)); sent += 1
    if not so.DRY:
        so.patch_state(token, {'payNoticeAt': stamp, 'payNoticeSent': str(sent)})
    print(f'Concluído ({sent} email(s)).' if not so.DRY else '(DRY_RUN: nada enviado)')


if __name__ == '__main__':
    main()
