#!/usr/bin/env python3
"""Envio automático das encomendas novas por email (Visitas em Campo).

Corre no GitHub Actions (09:00 e 16:00, hora de Maputo). Passos:
  1. entra no Firebase com a conta "robô" (só leitura, mais o documento settings/ordersMail);
  2. lê as visitas dos últimos 14 dias que têm encomenda;
  3. separa as novas (ou alteradas) desde o último envio, usando o registo guardado em settings/ordersMail;
  4. envia um email com o resumo (total por produto + detalhe) para os emails definidos na app;
  5. guarda o que foi enviado, para não repetir.
Variáveis de ambiente: BOT_EMAIL, BOT_PASSWORD, GMAIL_USER, GMAIL_APP_PASSWORD; opcionais: DEFAULT_RECIPIENTS, DRY_RUN=1.
Só usa a biblioteca padrão do Python.
"""
import hashlib, json, os, re, smtplib, ssl, sys, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

CAT = timezone(timedelta(hours=2))          # Maputo (sem hora de verão)
WINDOW_DAYS = 14
DRY = os.environ.get('DRY_RUN', '').strip() not in ('', '0', 'false')


def cfg():
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, '..', 'firebase-config.js'), 'firebase-config.js'):
        if os.path.exists(p):
            t = open(p, encoding='utf-8').read()
            k = re.search(r'apiKey:\s*"([^"]+)"', t)
            pid = re.search(r'projectId:\s*"([^"]+)"', t)
            if k and pid:
                return k.group(1), pid.group(1)
    raise SystemExit('firebase-config.js não encontrado')


API_KEY, PROJECT = cfg()
DOCS = f'https://firestore.googleapis.com/v1/projects/{PROJECT}/databases/(default)/documents'


def http(url, body=None, token=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method or ('POST' if data is not None else 'GET'))
    req.add_header('Content-Type', 'application/json')
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode() or 'null')
    except urllib.error.HTTPError as e:
        raise SystemExit(f'HTTP {e.code} em {url.split("?")[0]}: {e.read().decode()[:300]}')


def sign_in():
    email, pw = os.environ.get('BOT_EMAIL', ''), os.environ.get('BOT_PASSWORD', '')
    if not email or not pw:
        raise SystemExit('Faltam os segredos BOT_EMAIL / BOT_PASSWORD no GitHub.')
    r = http(f'https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={API_KEY}',
             {'email': email, 'password': pw, 'returnSecureToken': True})
    return r['idToken']


def dec(v):
    if 'stringValue' in v: return v['stringValue']
    if 'integerValue' in v: return int(v['integerValue'])
    if 'doubleValue' in v: return float(v['doubleValue'])
    if 'booleanValue' in v: return v['booleanValue']
    if 'timestampValue' in v: return v['timestampValue']
    if 'nullValue' in v: return None
    if 'arrayValue' in v: return [dec(x) for x in v['arrayValue'].get('values', [])]
    if 'mapValue' in v: return {k: dec(x) for k, x in v['mapValue'].get('fields', {}).items()}
    return None


def doc_to_dict(d):
    out = {k: dec(v) for k, v in d.get('fields', {}).items()}
    out['id'] = d['name'].rsplit('/', 1)[-1]
    return out


def get_doc(path, token):
    try:
        req = urllib.request.Request(f'{DOCS}/{path}')
        req.add_header('Authorization', 'Bearer ' + token)
        with urllib.request.urlopen(req, timeout=60) as r:
            return doc_to_dict(json.loads(r.read().decode()))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise SystemExit(f'HTTP {e.code} ao ler {path}: {e.read().decode()[:300]}')


def query(token, collection, where=None, fields=None, order=None, limit=None):
    sq = {'from': [{'collectionId': collection}]}
    if where: sq['where'] = where
    if fields: sq['select'] = {'fields': [{'fieldPath': f} for f in fields]}
    if order: sq['orderBy'] = [{'field': {'fieldPath': order}, 'direction': 'ASCENDING'}]
    if limit: sq['limit'] = limit
    res = http(f'{DOCS}:runQuery', {'structuredQuery': sq}, token)
    return [doc_to_dict(r['document']) for r in res if r.get('document')]


def patch_state(token, fields):
    def enc(v):
        if isinstance(v, bool): return {'booleanValue': v}
        if isinstance(v, int): return {'integerValue': str(v)}
        return {'stringValue': str(v)}
    mask = '&'.join('updateMask.fieldPaths=' + urllib.parse.quote(k) for k in fields)
    http(f'{DOCS}/settings/ordersMail?{mask}', {'fields': {k: enc(v) for k, v in fields.items()}}, token, 'PATCH')


def items_hash(v):
    items = [[o.get('product', ''), str(o.get('quantity', '')), o.get('unit', 'caixas')] for o in (v.get('orderItems') or [])]
    return hashlib.md5(json.dumps(items, ensure_ascii=False).encode()).hexdigest()[:10]


def fmt_dt(iso):
    try:
        d = datetime.fromisoformat(iso.replace('Z', '+00:00')).astimezone(CAT)
        return d.strftime('%d/%m/%Y, %H:%M')
    except Exception:
        return str(iso)


def num(q):
    try:
        return float(str(q).replace(',', '.'))
    except Exception:
        return 0.0


def fmt_qty(x):
    return str(int(x)) if abs(x - round(x)) < 1e-9 else ('%g' % round(x, 3))


def build_email(new, upd, clients, when):
    allv = new + upd
    totals, order = {}, []
    for v in allv:
        for o in v.get('orderItems') or []:
            k = (o.get('product', ''), o.get('unit', 'caixas'))
            if k not in totals:
                totals[k] = 0.0; order.append(k)
            totals[k] += num(o.get('quantity'))
    lines = [f'Encomendas novas até {when.strftime("%d/%m/%Y, %H:%M")} (hora de Maputo)', '']
    lines.append(f'{len(new)} encomenda(s) nova(s)' + (f' e {len(upd)} atualizada(s)' if upd else '') + '.')
    lines.append('')
    if order:
        lines.append('Total por produto:')
        for p, u in order:
            lines.append(f'- {p}: {fmt_qty(totals[(p, u)])} {u}')
        lines.append('')

    def block(title, vs):
        if not vs: return
        lines.append(title)
        for v in vs:
            c = clients.get(v.get('clientId')) or {}
            num_tag = f" [Nº {c['clientNumber']}]" if c.get('clientNumber') else ''
            sv = ' [sem visita]' if v.get('orderOnly') else ''
            lines.append(f"• {v.get('clientName', '')}{num_tag}{sv} ({v.get('vendorName', '')}, {fmt_dt(v.get('timestamp', ''))})")
            for o in v.get('orderItems') or []:
                lines.append(f"   - {o.get('product', '')}: {o.get('quantity', '')} {o.get('unit', 'caixas')}")
        lines.append('')
    block('Detalhe por cliente (novas):', sorted(new, key=lambda v: v.get('timestamp', '')))
    block('Encomendas atualizadas desde o último envio:', sorted(upd, key=lambda v: v.get('timestamp', '')))
    lines.append('Enviado automaticamente pela app Visitas em Campo.')
    subject = f'Encomendas {when.strftime("%d/%m/%Y %H:%M")} — {len(new)} nova(s)' + (f', {len(upd)} atualizada(s)' if upd else '')
    return subject, '\n'.join(lines)


def send_mail(to, subject, body):
    user, pw = os.environ.get('GMAIL_USER', ''), os.environ.get('GMAIL_APP_PASSWORD', '')
    if not user or not pw:
        raise SystemExit('Faltam os segredos GMAIL_USER / GMAIL_APP_PASSWORD no GitHub.')
    msg = EmailMessage()
    msg['From'] = f'Visitas em Campo <{user}>'
    msg['To'] = ', '.join(to)
    msg['Subject'] = subject
    msg.set_content(body)
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, context=ssl.create_default_context(), timeout=60) as s:
        s.login(user, pw.replace(' ', ''))
        s.send_message(msg)


def main():
    now = datetime.now(timezone.utc)
    when = now.astimezone(CAT)
    token = sign_in()
    st = get_doc('settings/ordersMail', token) or {}
    if st.get('enabled') is False:
        print('Envio automático desligado na app. Nada a fazer.'); return
    try:
        sent = json.loads(st.get('sent') or '{}')
    except Exception:
        sent = {}
    first = 'sent' not in st

    ro = get_doc('settings/orders', token) or {}
    to = [e.strip() for e in re.split(r'[,;]', ro.get('email') or '') if e.strip()] \
        or [e.strip() for e in re.split(r'[,;]', os.environ.get('DEFAULT_RECIPIENTS', 'anuar.matavele@primeroute-mz.com')) if e.strip()]

    since = (now - timedelta(days=WINDOW_DAYS)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    visits = query(token, 'visits', where={'fieldFilter': {'field': {'fieldPath': 'timestamp'}, 'op': 'GREATER_THAN_OR_EQUAL', 'value': {'stringValue': since}}}, order='timestamp')
    visits = [v for v in visits if v.get('orderItems')]
    day_start = when.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')

    new, upd, keep = [], [], {}
    for v in visits:
        h = items_hash(v)
        if first and v.get('timestamp', '') < day_start:
            keep[v['id']] = h; continue          # primeira execução: o que é anterior a hoje fica como já enviado
        if v['id'] not in sent: new.append(v)
        elif sent[v['id']] != h: upd.append(v)
        else: keep[v['id']] = h
    print(f'{len(visits)} encomendas na janela; {len(new)} novas, {len(upd)} atualizadas.')

    if not new and not upd:
        if first and not DRY:
            patch_state(token, {'sent': json.dumps(keep), 'lastRunAt': now.strftime('%Y-%m-%dT%H:%M:%S.000Z')})
        print('Sem encomendas novas. Nada enviado.'); return

    clients = {c['id']: c for c in query(token, 'clients', fields=['clientNumber'])}
    subject, body = build_email(new, upd, clients, when)
    print('Para:', ', '.join(to)); print('Assunto:', subject); print(body)
    if DRY:
        print('(DRY_RUN: não enviado)'); return
    send_mail(to, subject, body)
    for v in new + upd:
        keep[v['id']] = items_hash(v)
    patch_state(token, {'sent': json.dumps(keep), 'lastSentAt': now.strftime('%Y-%m-%dT%H:%M:%S.000Z'),
                        'lastCount': len(new) + len(upd), 'lastRunAt': now.strftime('%Y-%m-%dT%H:%M:%S.000Z')})
    print('Enviado.')


if __name__ == '__main__':
    main()
