import os
import json
import time
import warnings
import requests
from datetime import datetime, date
from google.oauth2 import service_account
from googleapiclient.discovery import build

warnings.filterwarnings('ignore')

# ── Config ────────────────────────────────────────────────────────────────────
SHOPIFY    = 'swiss-beauty-dev.myshopify.com'
TOKEN_URL  = 'https://backgroundprocessor.swiss-custom.site/api/public/token/generate'
TOKEN_KEY  = os.environ['TOKEN_KEY']
DEST_ID    = '10NEmeWHhit99ToTr-kTvEHyaC2fgOYd1v6quVKrZEZk'
INV_ID     = '1daV5kSvAf19z0LqZ9PKT2Vbae5rhULmi8qcNUEqAL4I'
PM_ID      = '1_ySi3vpJQoUfRXzFpNCWPRG3euZbeflQLSYCPD5UA3c'
NPD_CUTOFF = date(2026, 4, 10)

# ── Auth ──────────────────────────────────────────────────────────────────────
sa_json = os.environ.get('GOOGLE_SA_JSON', '').strip()
if sa_json:
    try:
        sa_info = json.loads(sa_json)
    except json.JSONDecodeError as e:
        raise SystemExit(f"GOOGLE_SA_JSON is not valid JSON: {e}")
    creds = service_account.Credentials.from_service_account_info(
        sa_info, scopes=['https://www.googleapis.com/auth/spreadsheets'])
else:
    creds = service_account.Credentials.from_service_account_file(
        '/Users/sahil/Documents/Product Master/product-master-502007-8819582162a6.json',
        scopes=['https://www.googleapis.com/auth/spreadsheets'])

svc = build('sheets', 'v4', credentials=creds)
print(f"  Auth: {creds.service_account_email}")

def sheets_get(sheet_id, range_):
    return svc.spreadsheets().values().get(
        spreadsheetId=sheet_id, range=range_).execute().get('values', [])

def get_token():
    r = requests.post(TOKEN_URL,
        headers={'Authorization': TOKEN_KEY, 'Content-Type': 'application/json'},
        json={'scopes': ['read_all_orders','read_products','read_customers','read_inventory','read_orders']})
    return r.json()['data']['token']

# ── Step 1: Pull all Shopify products/variants ────────────────────────────────
print("Step 1: Pulling Shopify products...")
token = get_token()
hdrs  = {'X-Shopify-Access-Token': token}
url   = f'https://{SHOPIFY}/admin/api/2024-01/products.json?limit=250&fields=id,title,variants'

seen_skus    = set()
shopify_data = {}   # sku → {title, variant, ean}
page = 0
while url:
    r = requests.get(url, headers=hdrs)
    if r.status_code == 429:
        time.sleep(2); continue
    if r.status_code == 401:
        token = get_token(); hdrs = {'X-Shopify-Access-Token': token}; continue
    if r.status_code != 200:
        print(f"  API error {r.status_code}"); break
    for product in r.json().get('products', []):
        p_title = (product.get('title') or '').strip().title()
        for v in product.get('variants', []):
            sku = (v.get('sku') or '').strip()
            if sku:
                seen_skus.add(sku)
                v_title = (v.get('title') or '').strip()
                if v_title in ('Default Title', 'default title', ''):
                    v_title = ''
                else:
                    v_title = v_title.title()
                shopify_data[sku] = {
                    'title':   p_title,
                    'variant': v_title,
                    'ean':     (v.get('barcode') or '').strip(),
                }
    page += 1
    link = r.headers.get('Link', '')
    url = None
    for part in link.split(','):
        if 'rel="next"' in part:
            url = part.split(';')[0].strip().strip('<>')

print(f"  {len(seen_skus)} unique Shopify SKUs from {page} pages")

# ── Step 2: Read Inventory Dashboard (primary SKU master) ─────────────────────
# Header at row 5 (index 4):
#  B(1)=New ERP (BC SKU), C(2)=Old SKU (Easyecom),
#  D(3)=Title, E(4)=Variant, G(6)=New EAN, I(8)=Parent Code,
#  J(9)=Status, K(10)=Category, L(11)=Sub Category, O(14)=Launch Type
print("Step 2: Reading Inventory Dashboard (SKU Master)...")
inv_raw = sheets_get(INV_ID, "'Inventory Dashboard'!A:O")

inv_by_bc     = {}
inv_by_old    = {}
inv_by_parent = {}
inv_by_ean    = {}   # ean → bc_sku (for fallback)

for row in inv_raw[4:]:
    def g(i): return row[i].strip() if len(row) > i and row[i] else ''
    bc      = g(1)
    old     = g(2)
    title   = g(3).title()
    variant = g(4)
    if variant.startswith('N/A') or variant.lower() in ('na', 'n/a', ''):
        variant = ''
    else:
        variant = variant.title()
    new_ean = g(6)
    parent  = g(8)
    status  = g(9)
    cat     = g(10)
    subcat  = g(11)
    ltype   = g(14)

    if bc:
        inv_by_bc[bc] = {
            'title': title, 'variant': variant, 'ean': new_ean,
            'status': status, 'cat': cat, 'subcat': subcat, 'ltype': ltype,
        }
        if new_ean and new_ean not in inv_by_ean:
            inv_by_ean[new_ean] = bc
    if old and old not in ('*', ''):
        inv_by_old[old] = bc
    if parent and parent not in ('*', ''):
        inv_by_parent[parent] = bc

print(f"  {len(inv_by_bc)} BC SKUs, {len(inv_by_old)} old→BC mappings, {len(inv_by_ean)} EAN mappings")

def resolve(shopify_sku, shopify_ean=''):
    """Return (bc_sku, data_dict) trying SKU then EAN fallback."""
    if shopify_sku in inv_by_bc:
        return shopify_sku, inv_by_bc[shopify_sku]
    if shopify_sku in inv_by_old:
        bc = inv_by_old[shopify_sku]
        return bc, inv_by_bc.get(bc, {})
    if shopify_sku in inv_by_parent:
        bc = inv_by_parent[shopify_sku]
        return bc, inv_by_bc.get(bc, {})
    if shopify_ean and shopify_ean in inv_by_ean:
        bc = inv_by_ean[shopify_ean]
        return bc, inv_by_bc.get(bc, {})
    return '', {}

# ── Step 3: Read Product Master Excel Report (secondary fallback) ──────────────
# col A=SKU(ERP), col Y(24)=EAN, col Z(25)=Status, col I(8)=Category,
# col N(13)=Parent SKU, col f(37)=Launch Date, col g(38)=Launch Type
print("Step 3: Reading Product Master Excel Report (fallback)...")
pm_raw = sheets_get(PM_ID, "'Product Master Excel Report'!A:AM")

pm_by_sku  = {}   # erp_sku → data
pm_by_ean  = {}   # ean     → erp_sku
pm_launch  = {}   # sku     → launch date

for row in pm_raw[1:]:
    def g(i): return row[i].strip() if len(row) > i and row[i] else ''
    code  = g(0).split()[0] if g(0) else ''
    name  = g(1).title()
    cat   = g(8)
    ean   = g(24)
    status= g(25)
    ld    = g(37)
    ltype = g(38)
    if not code:
        continue
    pm_by_sku[code] = {'title': name, 'ean': ean, 'status': status, 'cat': cat, 'ltype': ltype}
    if ean and ean not in pm_by_ean:
        pm_by_ean[ean] = code
    if ld and code not in pm_launch:
        pm_launch[code] = ld

print(f"  {len(pm_by_sku)} PM SKUs, {len(pm_by_ean)} EAN mappings")

def get_pm_fallback(shopify_sku, shopify_ean):
    """Try to find ERP SKU + data from PM sheet via SKU or EAN."""
    if shopify_sku in pm_by_sku:
        return shopify_sku, pm_by_sku[shopify_sku]
    if shopify_ean and shopify_ean in pm_by_ean:
        bc = pm_by_ean[shopify_ean]
        return bc, pm_by_sku.get(bc, {})
    return '', {}

def get_launch(sku, erp):
    for k in [sku, erp]:
        if k and k in pm_launch: return pm_launch[k]
    return ''

def launch_type_from_date(ld):
    if not ld: return ''
    for fmt in ('%d-%m-%y','%d-%m-%Y','%Y-%m-%d','%d/%m/%Y'):
        try:
            d = datetime.strptime(ld.strip(), fmt).date()
            return 'NPD' if d >= NPD_CUTOFF else 'EPD'
        except: pass
    return ''

# ── Step 4: Build Shopify rows ────────────────────────────────────────────────
print("Step 4: Building Shopify rows...")
rows = []
pm_fallback_count = 0
for sku in sorted(seen_skus):
    sf  = shopify_data.get(sku, {})
    sf_ean = sf.get('ean', '')

    erp, d = resolve(sku, sf_ean)

    # If Inventory Dashboard had no match, try Product Master as fallback
    if not erp:
        erp, d = get_pm_fallback(sku, sf_ean)
        if erp:
            pm_fallback_count += 1

    launch = get_launch(sku, erp)
    ltype  = d.get('ltype', '') or launch_type_from_date(launch)
    rows.append([
        sku, erp,
        d.get('ean', '') or sf_ean,
        d.get('title', '') or sf.get('title', ''),
        d.get('variant', '') or sf.get('variant', ''),
        launch,
        d.get('cat', ''),
        d.get('subcat', ''),
        d.get('status', ''),
        ltype,
    ])

print(f"  {len(rows)} Shopify rows ({pm_fallback_count} filled via PM fallback)")

# ── Step 5: ERP-only rows ─────────────────────────────────────────────────────
print("Step 5: Building ERP-only rows...")
matched_erp = set(r[1] for r in rows if r[1])
erp_only = []
for bc, d in sorted(inv_by_bc.items()):
    if bc in matched_erp or bc in seen_skus:
        continue
    launch = get_launch('', bc)
    ltype  = d.get('ltype', '') or launch_type_from_date(launch)
    erp_only.append([
        '', bc,
        d.get('ean', ''),
        d.get('title', ''),
        d.get('variant', ''),
        launch,
        d.get('cat', ''),
        d.get('subcat', ''),
        d.get('status', ''),
        ltype,
    ])
print(f"  {len(erp_only)} ERP-only rows")

# ── Step 6: Write to Main sheet ───────────────────────────────────────────────
print("Step 6: Writing to Main sheet...")
header   = [['Shopify SKU','ERP SKU','EAN','Product Title','Product Variant Title',
              'Launch Date','Category','Sub Category','Status','Launch Type']]
all_rows = header + rows + erp_only

svc.spreadsheets().values().clear(spreadsheetId=DEST_ID, range='Main!A:J').execute()

for i in range(0, len(all_rows), 1000):
    chunk = all_rows[i:i+1000]
    start = i + 1
    svc.spreadsheets().values().update(
        spreadsheetId=DEST_ID,
        range=f'Main!A{start}:J{start+len(chunk)-1}',
        valueInputOption='RAW',
        body={'values': chunk}
    ).execute()
    print(f"  Rows {start}–{start+len(chunk)-1} written")

print(f"\n✓ Done! {len(rows)} Shopify + {len(erp_only)} ERP-only = {len(all_rows)-1} total rows.")
