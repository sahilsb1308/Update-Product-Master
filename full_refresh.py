import os
import json
import time
import tempfile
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
sa_json = os.environ.get('GOOGLE_SA_JSON')
if sa_json:
    sa_info = json.loads(sa_json)
    creds = service_account.Credentials.from_service_account_info(
        sa_info, scopes=['https://www.googleapis.com/auth/spreadsheets'])
else:
    creds = service_account.Credentials.from_service_account_file(
        '/Users/sahil/Documents/Product Master/product-master-502007-8819582162a6.json',
        scopes=['https://www.googleapis.com/auth/spreadsheets'])
svc = build('sheets', 'v4', credentials=creds)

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

# ── Step 2: Read "Inventory Dashboard" sheet (the SKU Master) ─────────────────
# Header at row 5 (index 4):
#  A(0)=Old ERP, B(1)=New ERP (BC SKU), C(2)=Old SKU (Easyecom),
#  D(3)=Description (Title), E(4)=Description 2 (Variant),
#  F(5)=Old EAN, G(6)=New EAN, H(7)=Master Code, I(8)=Parent Code,
#  J(9)=Sku Status, K(10)=Category, L(11)=Sub Category, O(14)=Launch Type
print("Step 2: Reading Inventory Dashboard (SKU Master)...")
inv_raw = sheets_get(INV_ID, "'Inventory Dashboard'!A:O")

inv_by_bc     = {}   # bc_sku  → dict of all fields
inv_by_old    = {}   # old_sku → bc_sku
inv_by_parent = {}   # parent  → bc_sku

for row in inv_raw[4:]:   # skip 4 header rows; data from row 5 onward
    def g(i): return row[i].strip() if len(row) > i and row[i] else ''
    bc      = g(1)
    old     = g(2)
    title   = g(3).title()
    variant = g(4)
    if variant.startswith('N/A') or variant.lower() in ('na', 'n/a', ''):
        variant = ''
    else:
        variant = variant.title()
    new_ean  = g(6)
    parent   = g(8)
    status   = g(9)
    cat      = g(10)
    subcat   = g(11)
    ltype    = g(14)

    if bc:
        inv_by_bc[bc] = {
            'title': title, 'variant': variant,
            'ean': new_ean, 'status': status,
            'cat': cat, 'subcat': subcat, 'ltype': ltype,
        }
    if old and old not in ('*', ''):
        inv_by_old[old] = bc
    if parent and parent not in ('*', ''):
        inv_by_parent[parent] = bc

print(f"  {len(inv_by_bc)} BC SKUs, {len(inv_by_old)} old→BC mappings")

def resolve(shopify_sku):
    if shopify_sku in inv_by_bc:
        return shopify_sku, inv_by_bc[shopify_sku]
    if shopify_sku in inv_by_old:
        bc = inv_by_old[shopify_sku]
        return bc, inv_by_bc.get(bc, {})
    if shopify_sku in inv_by_parent:
        bc = inv_by_parent[shopify_sku]
        return bc, inv_by_bc.get(bc, {})
    return '', {}

# ── Step 3: Launch date from Product Master Excel Report ──────────────────────
print("Step 3: Reading Product Master for Launch Date...")
pm_raw = sheets_get(PM_ID, "'Product Master Excel Report'!A:AM")
pm_launch = {}
for row in pm_raw[1:]:
    def g(i): return row[i].strip() if len(row) > i and row[i] else ''
    code = g(0).split()[0] if g(0) else ''
    ld   = g(37)
    if code and ld and code not in pm_launch:
        pm_launch[code] = ld
print(f"  {len(pm_launch)} launch date entries")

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
for sku in sorted(seen_skus):
    erp, d = resolve(sku)
    sf      = shopify_data.get(sku, {})
    launch  = get_launch(sku, erp)
    ltype   = d.get('ltype', '') or launch_type_from_date(launch)
    rows.append([
        sku, erp,
        d.get('ean', '') or sf.get('ean', ''),
        d.get('title', '') or sf.get('title', ''),
        d.get('variant', '') or sf.get('variant', ''),
        launch,
        d.get('cat', ''),
        d.get('subcat', ''),
        d.get('status', ''),
        ltype,
    ])
print(f"  {len(rows)} Shopify rows")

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
