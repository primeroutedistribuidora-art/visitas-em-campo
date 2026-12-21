#!/usr/bin/env python3
"""Resumo semanal dos vendedores por email (Visitas em Campo).

Corre no GitHub Actions todas as segundas-feiras às 07:00 (hora de Maputo) e envia, para os emails definidos
na app (os mesmos das encomendas), o desempenho da semana anterior (segunda a domingo) de cada vendedor.
Usa a mesma conta "robô" e os mesmos segredos do envio das encomendas.
Variáveis de ambiente: BOT_EMAIL, BOT_PASSWORD, GMAIL_USER, GMAIL_APP_PASSWORD;
opcionais: DRY_RUN=1 (só mostra), FORCE=1 (envia mesmo que essa semana já tenha sido enviada), WEEK_START=AAAA-MM-DD (uma segunda-feira).
"""
import os, re, sys
from datetime import datetime, timedelta, timezone, date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import send_orders as so   # login, leitura do Firestore, envio de email

CAT = so.CAT
WD = ['seg', 'ter', 'qua', 'qui', 'sex', 'sáb', 'dom']
FORCE = os.environ.get('FORCE', '').strip() not in ('', '0', 'false')


def local_date(iso):
    try:
        return datetime.fromisoformat(str(iso).replace('Z', '+00:00')).astimezone(CAT).date()
    except Exception:
        return None


def delivered(v):
    return (v.get('delivery') or {}).get('status') == 'entregue'


def pl(k, s, p):
    return f'{k} {s if k == 1 else p}'


def dec1(x):
    return ('%.1f' % x).replace('.', ',')


def pct(x):
    return f'{round(x * 100)}%'


def metrics(V, monday, today, visits, orders_only, clients, plans):
    sunday = monday + timedelta(days=6)
    as_of = min(sunday, today)
    mine = [v for v in visits if v.get('vendorId') == V['id'] and v['_d']]
    allv = [v for v in mine if v['_d'] <= as_of]
    wk = [v for v in allv if v['_d'] >= monday]
    prev_n = len([v for v in mine if monday - timedelta(days=7) <= v['_d'] <= sunday - timedelta(days=7)])
    days = {}
    for v in wk:
        days[v['_d']] = days.get(v['_d'], 0) + 1
    active_days = len(days)
    missing = []
    for i in range(5):
        d = monday + timedelta(days=i)
        if d < today and d <= as_of and d not in days:
            missing.append(WD[i])
    n = len(wk)
    sales = len([v for v in wk if v.get('status') == 'venda'])
    foll = len([v for v in wk if v.get('status') == 'acompanhar'])
    no_comp = len([v for v in wk if v.get('noCompetition') and not (v.get('competition') or [])])
    comp_rec = len([v for v in wk if (v.get('competition') or [])])
    gps = len([v for v in wk if v.get('gps')])
    oo = [o for o in orders_only if o.get('vendorId') == V['id'] and o['_d'] and o['_d'] <= as_of]
    oo_wk = [o for o in oo if o['_d'] >= monday and (o.get('orderItems') or [])]
    orders_wk = len([v for v in wk if (v.get('orderItems') or [])]) + len(oo_wk)
    pend = [v for v in allv + oo if (v.get('orderItems') or []) and not delivered(v)]
    oldest = max([(as_of - v['_d']).days for v in pend], default=0)
    port = [c for c in clients if c.get('vendorId') == V['id'] and c.get('inactive') is not True]
    last = {}
    for v in visits:
        if v['_d'] and v['_d'] <= as_of and (v.get('clientId') not in last or v['_d'] > last[v['clientId']]):
            last[v.get('clientId')] = v['_d']
    def since(c):
        return (as_of - last[c['id']]).days if c['id'] in last else None
    never = len([c for c in port if c['id'] not in last])
    weekly_n = len([c for c in port if c.get('visitFrequency') == 'semanal'])
    weekly_late = len([c for c in port if c.get('visitFrequency') == 'semanal' and (since(c) is None or since(c) > 10)])
    wk_clients = {v.get('clientId') for v in wk}
    planned = hit = 0
    for i in range(7):
        d = monday + timedelta(days=i)
        if d > as_of:
            break
        pl_ = plans.get(f"{V['id']}_{d.strftime('%Y-%m')}")
        if pl_ and pl_.get('status') == 'confirmed':
            for cid in ((pl_.get('days') or {}).get(d.isoformat()) or []):
                planned += 1
                hit += 1 if cid in wk_clients else 0
    return dict(n=n, active_days=active_days, avg=(n / active_days if active_days else 0), missing=missing, sales=sales, foll=foll,
                conv=(sales / n if n else None), no_comp=no_comp, comp_rec=comp_rec, gps=gps, orders_wk=orders_wk, oo_wk=len(oo_wk),
                pend=len(pend), oldest=oldest, port_n=len(port), never=never, weekly_n=weekly_n, weekly_late=weekly_late,
                planned=planned, hit=hit, prev_n=prev_n, total_ever=len(mine))


def attention(m):
    f = []
    if m['n'] and m['missing']:
        f.append('dias úteis sem visitas: ' + ', '.join(m['missing']))
    if m['n'] and m['avg'] < 8:
        f.append(f"ritmo baixo: média de {dec1(m['avg'])} visitas por dia ativo")
    if m['pend']:
        f.append(f"{pl(m['pend'], 'encomenda', 'encomendas')} por confirmar entrega (a mais antiga com {m['oldest']} dias)")
    if m['weekly_late']:
        f.append(f"{pl(m['weekly_late'], 'cliente semanal', 'clientes semanais')} há mais de 10 dias sem visita")
    if m['n'] >= 8 and m['conv'] is not None and m['conv'] < 0.15:
        f.append(f"conversão baixa: {pl(m['sales'], 'venda', 'vendas')} em {m['n']} visitas ({m['foll']} a acompanhar)")
    if m['n'] >= 5 and m['no_comp'] / m['n'] >= 0.7:
        f.append(f"«sem concorrentes» marcado em {m['no_comp']} de {m['n']} visitas")
    if m['never']:
        f.append(f"{m['never']} de {m['port_n']} clientes da carteira por visitar")
    if m['n'] >= 5 and m['gps'] / m['n'] < 0.7:
        f.append(f"GPS confirmado só em {m['gps']} de {m['n']} visitas")
    return f


def build_email(rows, monday):
    sunday = monday + timedelta(days=6)
    rng = f"{monday.strftime('%d/%m')} a {sunday.strftime('%d/%m/%Y')}"
    active = [(V, m) for V, m in rows if m['total_ever']]
    tn = sum(m['n'] for _, m in rows)
    ts = sum(m['sales'] for _, m in rows)
    to_ = sum(m['orders_wk'] for _, m in rows)
    toos = sum(m['oo_wk'] for _, m in rows)
    tp = sum(m['pend'] for _, m in rows)
    L = [f'Resumo semanal da equipa — {rng}', '']
    L.append(f"Equipa: {pl(tn, 'visita', 'visitas')}, {pl(ts, 'venda', 'vendas')}" + (f" ({pct(ts / tn)} das visitas)" if tn else '')
             + f", {pl(to_, 'encomenda registada', 'encomendas registadas')}" + (f" (das quais {toos} sem visita)" if toos else '')
             + f". Encomendas por confirmar entrega: {tp}.")
    best = [(V, m) for V, m in rows if m['n'] >= 5 and m['conv'] is not None]
    if best:
        b = max(best, key=lambda x: x[1]['conv'])
        L.append(f"Melhor conversão: {b[0]['name']} ({pct(b[1]['conv'])}). Mais visitas: {max(rows, key=lambda x: x[1]['n'])[0]['name']} ({max(m['n'] for _, m in rows)}).")
    L.append('')
    L.append('Por vendedor:')
    for V, m in sorted(rows, key=lambda x: -x[1]['n']):
        L.append('')
        if not m['total_ever']:
            L.append(f"• {V['name']} — ainda sem visitas registadas na app ({pl(m['port_n'], 'cliente', 'clientes')} na carteira).")
            continue
        if not m['n']:
            L.append(f"• {V['name']} — sem visitas registadas esta semana.")
        else:
            d = f" · {'+' if m['n'] - m['prev_n'] >= 0 else ''}{m['n'] - m['prev_n']} face à semana anterior" if m['prev_n'] else ''
            L.append(f"• {V['name']} — {pl(m['n'], 'visita', 'visitas')} em {pl(m['active_days'], 'dia', 'dias')} (média {dec1(m['avg'])}/dia){d}")
            L.append(f"   Vendas: {m['sales']} ({pct(m['conv'])}) · A acompanhar: {m['foll']} · Encomendas: {m['orders_wk']}"
                     + (f" · Agenda cumprida: {pct(m['hit'] / m['planned'])} ({m['hit']}/{m['planned']})" if m['planned'] else ''))
        a = attention(m)
        if a:
            L.append('   Atenção: ' + '; '.join(a) + '.')
        elif m['n']:
            L.append('   Sem pontos críticos.')
    L += ['', 'Enviado automaticamente pela app Visitas em Campo (segunda-feira, 07:00).']
    return f'Resumo semanal da equipa {monday.strftime("%d/%m")} a {sunday.strftime("%d/%m/%Y")}', '\n'.join(L)


def main():
    now = datetime.now(timezone.utc)
    today = now.astimezone(CAT).date()
    ws = os.environ.get('WEEK_START', '').strip()
    monday = date.fromisoformat(ws) if ws else (today - timedelta(days=today.weekday()) - timedelta(days=7))
    token = so.sign_in()
    st = so.get_doc('settings/ordersMail', token) or {}
    if st.get('enabled') is False or st.get('weeklyEnabled') is False:
        print('Envio automático desligado na app. Nada a fazer.'); return
    if st.get('weeklyFor') == monday.isoformat() and not FORCE:
        print(f'O resumo da semana de {monday} já foi enviado. Nada a fazer.'); return
    ro = so.get_doc('settings/orders', token) or {}
    to = [e.strip() for e in re.split(r'[,;]', ro.get('email') or '') if e.strip()] \
        or [e.strip() for e in re.split(r'[,;]', os.environ.get('DEFAULT_RECIPIENTS', 'anuar.matavele@primeroute-mz.com')) if e.strip()]

    vendors = so.query(token, 'vendors', fields=['name'])
    clients = so.query(token, 'clients', fields=['vendorId', 'inactive', 'visitFrequency'])
    plans = {p['id']: p for p in so.query(token, 'plans')}
    allv = so.query(token, 'visits', fields=['vendorId', 'clientId', 'timestamp', 'status', 'noCompetition', 'competition', 'gps',
                                             'orderItems', 'delivery', 'orderOnly'])
    for v in allv:
        v['_d'] = local_date(v.get('timestamp'))
    visits = [v for v in allv if not v.get('orderOnly')]
    orders_only = [v for v in allv if v.get('orderOnly')]
    vendors = sorted([V for V in vendors if V.get('name')], key=lambda V: V['name'])
    rows = []
    for V in vendors:
        has_clients = any(c.get('vendorId') == V['id'] and c.get('inactive') is not True for c in clients)
        has_visits = any(v.get('vendorId') == V['id'] for v in visits)
        if has_clients or has_visits:
            rows.append((V, metrics(V, monday, today, visits, orders_only, clients, plans)))
    if not rows:
        print('Sem vendedores para o resumo.'); return
    subject, body = build_email(rows, monday)
    print('Para:', ', '.join(to)); print('Assunto:', subject); print(body)
    if so.DRY:
        print('(DRY_RUN: não enviado)'); return
    so.send_mail(to, subject, body)
    stamp = now.strftime('%Y-%m-%dT%H:%M:%S.000Z')
    so.patch_state(token, {'weeklyFor': monday.isoformat(), 'weeklySentAt': stamp})
    print('Enviado.')


if __name__ == '__main__':
    main()
