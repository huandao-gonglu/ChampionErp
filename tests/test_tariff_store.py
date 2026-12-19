"""模板更新的离线回归：只在系统临时目录制造样例，不调用账号或平台。"""
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from erp_web.international_shipping.tariff_store import (
    YA_HEADERS,
    YANDEX_FBS_AGENCY_FEE_RUB,
    col_name,
    compare,
    import_template,
    load_active,
    parse_template,
    read_current,
    read_version,
)

FIXTURES = Path(__file__).resolve().parent / 'fixtures'

YA = {
    'title': 'China CEL SUPER ECONOMY Extra Small',
    'carrier': 'CEL',
    'channel': 'SUPER ECONOMY',
    'category': 'Extra Small',
    'country': 'China',
    'transport': 'Auto',
    'dispatch_city': 'All partner warehouses',
    'rate': '300',
    'fixed': '83',
    'max_weight_kg': '0.5',
    'max_price_rub': '1500',
    'dimensions': 'Longest side ≤ 60 cm; sum of dimensions ≤ 90 cm',
    'battery': 'Yes',
    'liquid': 'No',
    'step_g': '1',
    'weight_type': 'Physical weight',
    'formula': 'Cost = a + (b / 1000) × m.',
}


def ya_row(**updates):
    row = {**YA, **updates}
    if row['category'] == 'All':
        row.setdefault('max_weight_kg', '30')
        if 'max_weight_kg' not in updates:
            row['max_weight_kg'] = '30'
        if 'max_price_rub' not in updates:
            row['max_price_rub'] = '—'
        if 'dimensions' not in updates:
            row['dimensions'] = '150 × 80 × 80 cm'
    return row


def xlsx(path, platform='yandex', rows=None, order=None, row_shift=0, labels=None):
    headers = YA_HEADERS
    keys = order or list(headers)
    labels = labels or {}
    rows = rows if rows is not None else [YA]
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'

    def cell(col, row, v):
        address = col_name(col) + str(row)
        if isinstance(v, dict):
            return f'<c r="{address}" t="str"><f>{escape(v["formula"])}</f><v>{escape(v.get("cached", ""))}</v></c>'
        return f'<c r="{address}" t="inlineStr"><is><t>{escape(str(v))}</t></is></c>'

    header_row = row_shift + 1
    parts = [f'<row r="{header_row}">' + ''.join(cell(i, header_row, labels.get(k, headers[k][1])) for i, k in enumerate(keys, 1)) + '</row>']
    for n, row in enumerate(rows, header_row + 1):
        parts.append(f'<row r="{n}">' + ''.join(cell(i, n, row.get(k, '')) for i, k in enumerate(keys, 1)) + '</row>')
    with ZipFile(path, 'w', ZIP_DEFLATED) as z:
        z.writestr('xl/workbook.xml', f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Commercial Offer" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{ns}"><sheetData>{"".join(parts)}</sheetData></worksheet>')


def test_yandex_import_preview_and_version_integrity(tmp_path):
    source = tmp_path / 'source.xlsx'
    xlsx(source)
    first = import_template(source, 'yandex', tmp_path / 'rules')
    original = load_active(tmp_path / 'rules', 'yandex')
    xlsx(source, rows=[{**YA, 'fixed': 100}])
    preview = import_template(source, 'yandex', tmp_path / 'rules', preview=True)
    assert len(preview['changed']) == 1
    assert load_active(tmp_path / 'rules', 'yandex') == original
    latest = import_template(source, 'yandex', tmp_path / 'rules')
    assert latest['after_version'] != first['after_version']
    assert read_version(tmp_path / 'rules', first['after_version']) == original


def test_yandex_headers_units_and_formulas_are_checked(tmp_path):
    source = tmp_path / 'source.xlsx'
    xlsx(source, labels={'rate': 'Per lb, RUB'})
    with pytest.raises(ValueError, match='表头'):
        parse_template(source, 'yandex')
    xlsx(source, rows=[{**YA, 'fixed': {'formula': '1+1', 'cached': '2'}}])
    with pytest.raises(ValueError, match='公式'):
        parse_template(source, 'yandex')
    xlsx(source, rows=[{**YA, 'dispatch_city': 'Unknown Hub'}])
    with pytest.raises(ValueError, match='未识别的发运仓'):
        parse_template(source, 'yandex')


def test_yandex_reordered_headers_preserve_rules(tmp_path):
    source = tmp_path / 'source.xlsx'
    xlsx(source)
    original, _ = parse_template(source, 'yandex')
    xlsx(source, order=list(reversed(YA_HEADERS)), row_shift=8)
    changed, _ = parse_template(source, 'yandex')
    assert not compare(original, changed)['changed']


def test_future_tariff_does_not_activate(tmp_path):
    source = tmp_path / 'source.xlsx'
    xlsx(source)
    result = import_template(source, 'yandex', tmp_path / 'rules', (date.today() + timedelta(days=1)).isoformat())
    assert not read_current(tmp_path / 'rules')['platforms']
    assert read_version(tmp_path / 'rules', result['after_version'])


def test_official_20261215_ru_and_en_workbooks_parse_identically():
    ru_pack, _ = parse_template(FIXTURES / 'yandex_china_20261215.xlsx', 'yandex', effective_date='2026-12-15')
    en_pack, _ = parse_template(FIXTURES / 'yandex_china_20261215_en.xlsx', 'yandex', effective_date='2026-12-15')
    diff = compare(ru_pack, en_pack)
    assert diff['added'] == [] and diff['removed'] == [] and diff['changed'] == [] and diff['policy_change'] is None
    rules = {r['name']: r for r in ru_pack['content']['rules']}
    assert len(rules) == 21
    assert ru_pack['content']['policies']['fbs_agency_fee']['amount_rub'] == YANDEX_FBS_AGENCY_FEE_RUB
    assert ru_pack['content']['policies']['extra_small']['max_g'] == '500'
    assert ru_pack['content']['policies']['extra_small']['price_max_rub'] == '1500'
    assert rules['China Land (Super Economy Other) GUOO (GTA)']['fixed'] == '198'
    assert rules['China Land (Super Economy Other) GUOO (GTA)']['per_g'] == '0.352'
    assert rules['China Land (Super Economy Other) GUOO (GTA)']['liquid'] is True
    assert rules['China Land+Air (Express Other) GUOO (GTA)']['fixed'] == '193'
    assert rules['China Land+Air (Express Other) GUOO (GTA)']['per_g'] == '0.569'
    assert rules['China Land+Air (Express Other) GUOO (GTA)']['liquid'] is False
    assert rules['China Air (Super Express Other) UNI']['per_g'] == '0.895'
    assert rules['China Air (Super Express Other) UNI']['battery_note'] == '≤ 100 Wh'
    assert rules['China Air (Super Express (Special) Other) GBS']['volume_divisor_g'] == '6'
    assert rules['China Air (Super Express (Special) Other) GBS']['step_g'] == '100'
    assert rules['China Air (Super Express (Special) Other) GBS']['min_monthly_orders'] == 200
    assert rules['China Land (Super Economy (Dangerous) Other) GBS (Ural)']['volume_divisor_g'] == '6'
    assert rules['China Land+Air (Express Other) ATC']['step_g'] == '100'
    assert rules['China Land+Air (Express Other) ATC']['max_g'] == '25000'
    assert rules['China Land+Air (Express Other) CEL']['step_g'] == '1'
    assert rules['China Land+Air (Express Other) CEL']['max_sum_cm'] == '150'
    assert not any('Urumqi' in name or 'Heihe' in name for name in rules)
