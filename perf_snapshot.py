"""Export a comparable TA/Engine performance snapshot & standalone HTML report.

Hotkeys:
  - F10 (default): save single-file self-contained HTML report directly to Desktop
    (COD_HQ_F8_Report_<YYYYMMDD_HHMMSS>.html) — zero external files or CDN needed.
  - F9: save full snapshot folder under output/perf_snapshots/<stamp>/ containing
    report.html, raw PNGs, metrics.json, and metrics.csv (plus latest_report.html).
"""
import argparse
import base64
import csv
import html
import json
import os
import shutil
import sys
import time
from pathlib import Path

from studio_preview import f8_channels
import profiles

ROOT = Path(__file__).resolve().parent
DEFAULT_STATE = ROOT / 'output' / 'cod_hq_live' / 'live_buffers' / 'state.json'
DEFAULT_OUT_ROOT = ROOT / 'output' / 'perf_snapshots'

METRIC_META = [
    ('full_w', 'px', 'Internal render width'),
    ('full_h', 'px', 'Internal render height'),
    ('out_w', 'px', 'Output display width'),
    ('out_h', 'px', 'Output display height'),
    ('upscale_pct', '%', 'Internal / Output resolution ratio'),
    ('frame_ms', 'ms', 'Present-to-present frame time'),
    ('fps', 'fps', 'Instant frames per second'),
    ('addon_gpu_ms', 'ms', 'CodLive addon GPU overhead'),
    ('draws', 'count', 'Direct Draw calls'),
    ('draws_indexed', 'count', 'Direct DrawIndexed calls'),
    ('indirect', 'count', 'ExecuteIndirect calls'),
    ('dispatches', 'count', 'Compute Dispatch calls'),
    ('shadow_draws', 'count', 'Shadow pass draw calls'),
    ('prepass_draws', 'count', 'Visibility PrePass draw calls'),
    ('opaque_draws', 'count', 'Opaque Material pass draw calls'),
    ('trans_draws', 'count', 'Forward / Translucency draw calls'),
    ('rt_count', 'count', 'Non-BC screen/UAV RT count'),
    ('rt_vram_mb', 'MB', 'Estimated RT VRAM footprint'),
    ('probe_3d_count', 'count', 'Texture3D Probe/Volume count'),
    ('probe_3d_vram_mb', 'MB', 'Estimated 3D volume VRAM'),
    ('csm_w', 'px', 'CSM cascade width'),
    ('csm_h', 'px', 'CSM cascade height'),
    ('csm_cascades', 'count', 'CSM cascade count'),
    ('visible_clusters', 'count', 'Unique visible clusters on screen'),
    ('avg_px_per_cluster', 'px', 'Avg full-res pixels per cluster'),
    ('micro_tri_pct', '%', '8x8 tiles with <4 px/tri (red+orange)'),
    ('msaa_edge_pct', '%', 'Pixels with >1 unique MSAA sample'),
    ('vrs_coarse_pct', '%', 'Pixels shaded at <4 samples (VRS saving)'),
    ('trans_cov_pct', '%', 'Forward/Translucency screen coverage'),
    ('proxy_pct', '%', 'Pool1 or far-field (>=35m) coverage'),
    ('proxy_takeover_p10_m', 'm', 'Approx p10 proxy takeover distance'),
    ('z_p1_m', 'm', 'Depth p1 (near percentile)'),
    ('z_p50_m', 'm', 'Depth p50 (median)'),
    ('z_p99_m', 'm', 'Depth p99 (far percentile)'),
    ('vel_p50_px', 'px', 'Motion vector p50 magnitude'),
    ('vel_p99_px', 'px', 'Motion vector p99 magnitude'),
    ('center_z_m', 'm', 'Crosshair metric depth'),
    ('center_cluster_id', 'id', 'Crosshair cluster ID'),
    ('center_px_per_tri', 'px/tri', 'Crosshair tile px/tri'),
]

UE_COUNTERPARTS = {
    1: 'UE Nanite Clusters / Mesh LOD Coloration (viewmode lodcoloration)',
    2: 'UE HLOD Coloration / Far Shadow & Proxy Takeover Distance',
    3: 'UE Quad Overdraw / Nanite Pixel-per-Triangle Density',
    4: 'UE SceneDepth (Linear Metric Meters, Fixed Log 0.15m..200m)',
    5: 'UE Material / Shading Binning Complexity (IW9 VBR Work Queue)',
    6: 'UE Software/Hardware VRS (r.VRS.Visualize)',
    7: 'MSAA 4x Complex Edge Stencil / Sample Frequency Mask',
    8: 'UE Shader Complexity (Translucency Overdraw & Forward Pass Draws)',
    9: 'UE Volumetric Lightmap / Sky-GI Irradiance Probes',
    10: 'UE CSM / VSM Shadow Atlas & Shadow Pass Draw Budget',
    11: 'Screen-Space Sun Shadow Mask / Contact Shadow Penumbra',
    12: 'UE GTAO / Screen-Space Ambient Occlusion (r.GTAO)',
    13: 'UE Visualize Motion Blur / Velocity Buffer (Screen Pixels)',
    14: 'UE Volumetric Fog (1/4-Res Raymarching Grid Inspection)',
    15: 'Cluster / Draw Call Batching Granularity',
    16: 'UE RenderResourceViewer / RHI Transient & Persistent RT VRAM',
    17: 'GTAO World/View Bent Normal (Octahedral Hi-16)',
}


def default_desktop_dir() -> Path:
    env = os.environ.get('COD_F8_HTML_DIR')
    if env:
        return Path(env)
    desk = Path.home() / 'Desktop'
    if desk.is_dir():
        return desk
    return DEFAULT_OUT_ROOT


def _resolve_state_path(state_path=None) -> Path:
    p = Path(state_path) if state_path else DEFAULT_STATE
    if not p.is_file():
        raise FileNotFoundError(f'Missing state.json: {p}')
    return p


def _encode_png_b64(img_path: Path) -> str:
    try:
        raw = img_path.read_bytes()
        return 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')
    except Exception:
        return ''


def _fmt_stat_pills(stats: dict) -> list:
    pills = []
    if not isinstance(stats, dict):
        return pills
    for k, v in stats.items():
        if isinstance(v, (dict, list)):
            txt = f'{k}: {json.dumps(v, ensure_ascii=False)}'
        else:
            txt = f'{k}: {v}'
        if len(txt) <= 64:
            pills.append(txt)
    return pills[:8]


def _group_for_item(item_id: int, prof=None) -> str:
    p = prof or f8_channels.active_profile()
    for gi, grp in enumerate(p.GROUPS):
        if item_id in grp:
            return p.GROUP_KEYS[gi]
    return 'REF'


def _group_label(item_id: int, prof=None) -> str:
    p = prof or f8_channels.active_profile()
    for gi, grp in enumerate(p.GROUPS):
        if item_id in grp:
            return f'{p.GROUP_KEYS[gi]} · {p.GROUP_NAMES[gi]}'
    return '参考视图'


def _profile_for_state(st: dict):
    pname = st.get('profile')
    if not pname:
        pname = 'df_ue4' if st.get('source') == 'RESHADE_LIVE_DF_UE4_GBUFFER' else 'cod_iw9'
    return profiles.get_profile(pname)


def _safe_json_for_script(obj) -> str:
    return json.dumps(obj, ensure_ascii=False).replace('</', '<\\/')


def _num_val(perf: dict, key: str, default=0):
    v = perf.get(key, default)
    return default if v is None else v


def build_html_report(st: dict, st_dir: Path, exported_at: str, stamp: str) -> str:
    prof = _profile_for_state(st)
    is_ue = (prof.NAME == 'df_ue4')
    perf = dict(st.get('perf') or {})
    items_raw = st.get('items') or {}

    view_ids = list(prof.ORDER)
    if '17' in items_raw:
        view_ids.append(17)

    report_items = []
    for iid in view_ids:
        ent = items_raw.get(str(iid))
        if iid in prof.ITEMS:
            meta = prof.ITEMS[iid]
            num = meta['num']
            name = meta['name']
            english = meta['english']
            units = meta['units']
            question = meta.get('question', '')
            legend = meta.get('legend', '')
        else:
            meta17 = prof.REF_ITEM_17
            num = meta17['num']
            name = meta17['name']
            english = meta17['english']
            units = meta17['units']
            question = meta17.get('question', '')
            legend = meta17.get('legend', '')

        if ent and ent.get('file'):
            img_path = Path(st_dir) / ent['file']
            data_uri = _encode_png_b64(img_path) if img_path.is_file() else ''
            status = ent.get('status') or '真实捕获'
            note = ent.get('note', '')
            w = int(ent.get('w', 0) or 0)
            h = int(ent.get('h', 0) or 0)
            fmt = ent.get('format', '')
            samples = int(ent.get('samples', 1) or 1)
            slot = int(ent.get('slot', -1))
            present = int(ent.get('present', st.get('addon_present', 0)) or 0)
            stats = ent.get('stats') or {}
        else:
            data_uri = ''
            status = '未输出'
            note = '本次快照尚未捕获到该缓冲'
            w = h = 0
            fmt = ''
            samples = 1
            slot = -1
            present = 0
            stats = {}

        report_items.append({
            'id': iid,
            'num': num,
            'group': _group_for_item(iid, prof),
            'group_label': _group_label(iid, prof),
            'name': name,
            'english': english,
            'units': units,
            'question': question,
            'legend': legend,
            'ue': prof.UE_COUNTERPARTS.get(iid, ''),
            'status': status,
            'note': note,
            'w': w,
            'h': h,
            'format': fmt,
            'samples': samples,
            'slot': slot,
            'present': present,
            'stats': stats,
            'pills': _fmt_stat_pills(stats),
            'img': data_uri,
        })

    fw = int(_num_val(perf, 'full_w', st.get('full_w', 0)))
    fh = int(_num_val(perf, 'full_h', st.get('full_h', 0)))
    ow = int(_num_val(perf, 'out_w', 0))
    oh = int(_num_val(perf, 'out_h', 0))
    up = float(_num_val(perf, 'upscale_pct', (100.0 * fw / ow) if (fw and ow) else 0.0))
    fms = float(_num_val(perf, 'frame_ms', 0.0))
    fps = float(_num_val(perf, 'fps', (1000.0 / fms) if fms > 0.01 else 0.0))
    agpu = float(_num_val(perf, 'addon_gpu_ms', 0.0))
    draws_total = int(_num_val(perf, 'draws', 0)) + int(_num_val(perf, 'draws_indexed', 0)) + int(_num_val(perf, 'indirect', 0))
    disp = int(_num_val(perf, 'dispatches', 0))
    sd = int(_num_val(perf, 'shadow_draws', 0))
    pd = int(_num_val(perf, 'prepass_draws', 0))
    od = int(_num_val(perf, 'opaque_draws', 0))
    td = int(_num_val(perf, 'trans_draws', 0))
    rt_cnt = int(_num_val(perf, 'rt_count', 0))
    rt_mb = float(_num_val(perf, 'rt_vram_mb', 0.0))
    p3_cnt = int(_num_val(perf, 'probe_3d_count', 0))
    p3_mb = float(_num_val(perf, 'probe_3d_vram_mb', 0.0))
    mt = float(_num_val(perf, 'micro_tri_pct', 0.0))
    vc = int(_num_val(perf, 'visible_clusters', 0))
    apc = float(_num_val(perf, 'avg_px_per_cluster', 0.0))
    cz = float(_num_val(perf, 'center_z_m', 0.0))
    me = float(_num_val(perf, 'msaa_edge_pct', 0.0))
    vrs = float(_num_val(perf, 'vrs_coarse_pct', 0.0))
    tcov = float(_num_val(perf, 'trans_cov_pct', 0.0))
    vp50 = float(_num_val(perf, 'vel_p50_px', 0.0))
    vp99 = float(_num_val(perf, 'vel_p99_px', 0.0))

    source = str(st.get('source', prof.SOURCE_TAG))
    addon_frame = int(st.get('addon_frame', 0) or 0)
    addon_present = int(st.get('addon_present', 0) or 0)
    active_meta = prof.METRIC_META if is_ue else METRIC_META

    metric_rows = [
        {'metric': k, 'value': perf.get(k, ''), 'unit': u, 'note': n}
        for k, u, n in active_meta
    ]

    # Build HTML cards
    cards_html = []
    for idx, it in enumerate(report_items):
        status_cls = 'ok' if it['status'] == '真实捕获' else ('warn' if it['status'].startswith('真实') else 'muted')
        if it['img']:
            img_block = (
                f'<img src="{it["img"]}" alt="{html.escape(it["num"] + " " + it["name"], quote=True)}" '
                f'loading="lazy" />'
            )
        else:
            img_block = '<div class="empty-img">未输出</div>'

        meta_bits = []
        if it['w'] and it['h']:
            meta_bits.append(f'{it["w"]}×{it["h"]}')
        if it['format'] != '':
            meta_bits.append(f'fmt{it["format"]}')
        if it['samples'] > 1:
            meta_bits.append(f'{it["samples"]}x MSAA')
        if it['slot'] >= 0:
            meta_bits.append(f's{it["slot"]:02d}')
        meta_line = ' · '.join(meta_bits) if meta_bits else '规格卡'

        pills_html = ''.join(f'<span class="pill">{html.escape(p, quote=True)}</span>' for p in it['pills'])
        cards_html.append(f"""
        <article class="card" data-group="{html.escape(it['group'], quote=True)}" data-idx="{idx}">
          <div class="card-head">
            <div>
              <span class="badge-num">{html.escape(it['num'], quote=True)}</span>
              <span class="card-title">{html.escape(it['name'], quote=True)}</span>
              <span class="card-en">{html.escape(it['english'], quote=True)}</span>
            </div>
            <span class="chip {status_cls}">{html.escape(it['status'], quote=True)}</span>
          </div>
          <div class="thumb" onclick="openLightbox({idx})" title="点击放大并支持本地截图并排对比">
            {img_block}
            <div class="thumb-hint">点击放大 / A-B 对比</div>
          </div>
          <div class="card-body">
            <div class="q">{html.escape(it['question'], quote=True)}</div>
            <div class="note">{html.escape(it['note'], quote=True)}</div>
            <div class="meta-line"><span>{html.escape(meta_line, quote=True)}</span><span class="unit">[{html.escape(it['units'], quote=True)}]</span></div>
            <div class="legend">色标：{html.escape(it['legend'], quote=True)}</div>
            <div class="ue">自研/UE 对标：{html.escape(it['ue'], quote=True)}</div>
            {f'<div class="pills">{pills_html}</div>' if pills_html else ''}
          </div>
        </article>
        """)

    # RT Top Bars
    rt_top = list(perf.get('rt_top') or [])
    max_rt_mb = max([float(x.get('mb', 1.0)) for x in rt_top] + [1.0])
    rt_bars = []
    for r in rt_top:
        mb = float(r.get('mb', 0.0))
        pct = max(2.0, min(100.0, (mb / max_rt_mb) * 100.0))
        kind = 'msaa' if int(r.get('samples', 1)) > 1 else ('depth' if r.get('depth') else 'color')
        tag = 'D' if r.get('depth') else 'C'
        lbl = f"{r.get('w',0)}×{r.get('h',0)} a{r.get('arr',1)} s{r.get('samples',1)} f{r.get('fmt',0)} [{tag}]"
        rt_bars.append(
            f'<div class="bar-row"><div class="bar-lbl">{html.escape(lbl, quote=True)}</div>'
            f'<div class="bar-track"><div class="bar-fill {kind}" style="width:{pct:.1f}%"></div></div>'
            f'<div class="bar-val">{mb:.1f} MB</div></div>'
        )
    rt_bars_html = ''.join(rt_bars) if rt_bars else '<div class="muted">暂无 rt_top 明细</div>'

    vol_top = list(perf.get('vol_3d_top') or [])
    vol_chips = ''.join(
        f'<span class="pill">{int(v.get("w",0))}×{int(v.get("h",0))}×{int(v.get("d",1))} · fmt{v.get("fmt",0)} · {float(v.get("mb",0)):.1f} MB</span>'
        for v in vol_top
    ) or '<span class="muted">暂无 vol_3d_top 明细</span>'

    # Metrics Table
    t_rows = ''.join(
        f'<tr><td class="mono">{html.escape(r["metric"], quote=True)}</td>'
        f'<td class="mono num">{html.escape(str(r["value"]), quote=True)}</td>'
        f'<td class="muted">{html.escape(r["unit"], quote=True)}</td>'
        f'<td>{html.escape(r["note"], quote=True)}</td></tr>'
        for r in metric_rows
    )

    # JSON payload embedded strictly inside script (without raw PNGs in download JSON)
    export_payload = {
        'stamp': stamp,
        'exported_at': exported_at,
        'source': source,
        'addon_frame': addon_frame,
        'addon_present': addon_present,
        'perf': perf,
        'metrics': metric_rows,
        'items': [
            {k: v for k, v in it.items() if k != 'img'}
            for it in report_items
        ],
    }
    embedded_json = _safe_json_for_script(export_payload)

    title_txt = f'{prof.DISPLAY_NAME} F8 实时诊断报告 · {stamp}'
    cap_count = sum(1 for it in report_items if it['img'])

    if is_ue:
        pbr_v = float(_num_val(perf, 'pbr_violation_pct', 0.0))
        non_dl = float(_num_val(perf, 'non_default_lit_pct', 0.0))
        low_r = float(_num_val(perf, 'low_rough_pct', 0.0))
        ssr_c = float(_num_val(perf, 'ssr_cov_pct', 0.0))
        sh_mb = float(_num_val(perf, 'shadow_pool_mb', 0.0))
        ssao_m = float(_num_val(perf, 'ssao_mean', 0.0))
        kpi5_html = (
            f'<div class="kpi"><div class="k-lbl">PBR 违规与高开销模型</div>'
            f'<div class="k-val mono">{pbr_v:.1f}%</div>'
            f'<div class="k-sub">非DefaultLit {non_dl:.1f}% · 低粗糙 {low_r:.1f}%</div></div>'
        )
        kpi6_html = (
            f'<div class="kpi"><div class="k-lbl">阴影池 / SSAO / SSR / MV</div>'
            f'<div class="k-val mono">{sh_mb:.0f} MB / {ssr_c:.1f}%</div>'
            f'<div class="k-sub">SSAO {ssao_m:.2f} · 半透明 {tcov:.1f}% · MV p99={vp99:.2f}px</div></div>'
        )
        draw_sub = f'S:{sd} · Pre:{pd} · BP:{int(_num_val(perf, "basepass_draws", od))} · Lt:{int(_num_val(perf, "lighting_draws", 0))} · Trn:{td}'
    else:
        kpi5_html = (
            f'<div class="kpi"><div class="k-lbl">微三角与 Cluster</div>'
            f'<div class="k-val mono">{mt:.1f}%</div>'
            f'<div class="k-sub">{vc} 个 · {apc:.0f} px/C · Z:{cz:.1f}m</div></div>'
        )
        kpi6_html = (
            f'<div class="kpi"><div class="k-lbl">MSAA / VRS / 运动矢量</div>'
            f'<div class="k-val mono">{me:.1f}% / {vrs:.1f}%</div>'
            f'<div class="k-sub">半透明 {tcov:.1f}% · MV p50={vp50:.2f} / p99={vp99:.2f}px</div></div>'
        )
        draw_sub = f'S:{sd} · Pre:{pd} · Opq:{od} · Trn:{td}'

    group_tabs_html = ''.join(
        f'<button class="tab" data-filter="{prof.GROUP_KEYS[gi]}" onclick="setGroup(\'{prof.GROUP_KEYS[gi]}\', this)">{prof.GROUP_KEYS[gi]} · {html.escape(prof.GROUP_NAMES[gi], quote=True)}</button>'
        for gi in range(len(prof.GROUPS))
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title_txt, quote=True)}</title>
<style>
  :root {{
    --bg: #0b0f16;
    --panel: #121925;
    --panel2: #172030;
    --line: #27354a;
    --text: #e6eef7;
    --muted: #8ea1b8;
    --mint: #34d399;
    --gold: #fbbf24;
    --blue: #60a5fa;
    --orange: #f97316;
    --red: #f87171;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 0;
    background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Microsoft YaHei UI", "Segoe UI", sans-serif;
    line-height: 1.45;
  }}
  .wrap {{ max-width: 1680px; margin: 0 auto; padding: 18px 20px 48px; }}
  .mono {{ font-family: Consolas, "Cascadia Mono", ui-monospace, monospace; }}
  .muted {{ color: var(--muted); }}
  header.top {{
    display: flex; flex-wrap: wrap; gap: 14px; align-items: center; justify-content: space-between;
    background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 14px 18px;
    margin-bottom: 14px;
  }}
  .title-block h1 {{ margin: 0; font-size: 20px; letter-spacing: 0.3px; }}
  .title-block .sub {{ margin-top: 4px; font-size: 12px; color: var(--muted); }}
  .actions {{ display: flex; flex-wrap: wrap; gap: 8px; }}
  button, .btn {{
    background: var(--panel2); color: var(--text); border: 1px solid var(--line);
    border-radius: 6px; padding: 7px 12px; font-size: 12px; cursor: pointer;
    transition: border-color .15s, background .15s;
  }}
  button:hover, .btn:hover {{ border-color: var(--mint); background: #1a2a38; }}
  button.primary {{ background: #133b34; border-color: #2f8572; color: var(--mint); font-weight: 600; }}
  button.active {{ background: #16403a; border-color: var(--mint); color: var(--mint); }}
  .kpi-grid {{
    display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 10px; margin-bottom: 14px;
  }}
  @media (max-width: 1280px) {{ .kpi-grid {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }} }}
  @media (max-width: 680px) {{ .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
  .kpi {{
    background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 11px 13px;
  }}
  .kpi .k-lbl {{ font-size: 11px; color: var(--muted); margin-bottom: 4px; }}
  .kpi .k-val {{ font-size: 19px; font-weight: 700; color: var(--text); }}
  .kpi .k-sub {{ font-size: 11px; color: var(--muted); margin-top: 4px; }}
  .toolbar {{
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between;
    margin-bottom: 12px; padding: 8px 12px;
    background: var(--panel); border: 1px solid var(--line); border-radius: 8px;
  }}
  .tabs, .toggles {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .grid {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px;
  }}
  .grid.cols4 {{ grid-template-columns: repeat(4, minmax(0, 1fr)); }}
  @media (max-width: 1100px) {{ .grid.cols4 {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
  @media (max-width: 720px) {{ .grid, .grid.cols4 {{ grid-template-columns: 1fr; }} }}
  .card {{
    background: var(--panel); border: 1px solid var(--line); border-radius: 10px; overflow: hidden;
    display: flex; flex-direction: column;
  }}
  .card.hidden {{ display: none; }}
  .card-head {{
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 8px 11px; background: var(--panel2); border-bottom: 1px solid var(--line);
  }}
  .badge-num {{
    display: inline-block; padding: 2px 6px; border-radius: 4px;
    background: #173c36; color: var(--mint); font-weight: 700; font-size: 11px; margin-right: 6px;
  }}
  .card-title {{ font-weight: 600; font-size: 13px; }}
  .card-en {{ font-size: 11px; color: var(--muted); margin-left: 6px; }}
  .chip {{ font-size: 11px; padding: 2px 7px; border-radius: 999px; white-space: nowrap; }}
  .chip.ok {{ background: #10382d; color: var(--mint); border: 1px solid #236f5a; }}
  .chip.warn {{ background: #3b2d12; color: var(--gold); border: 1px solid #75581e; }}
  .chip.muted {{ background: #1d2534; color: var(--muted); border: 1px solid var(--line); }}
  .thumb {{
    position: relative; background: #06090e; display: flex; align-items: center; justify-content: center;
    cursor: zoom-in; min-height: 180px; border-bottom: 1px solid var(--line);
  }}
  .grid.cols4 .thumb {{ min-height: 120px; }}
  .thumb img {{ width: 100%; height: auto; display: block; }}
  body.nearest img {{ image-rendering: pixelated; }}
  .thumb-hint {{
    position: absolute; right: 8px; bottom: 8px; padding: 2px 7px; border-radius: 4px;
    background: rgba(8, 12, 20, 0.78); color: #cbd5e1; font-size: 10px; opacity: 0; transition: opacity .15s;
  }}
  .thumb:hover .thumb-hint {{ opacity: 1; }}
  .empty-img {{ color: var(--muted); padding: 48px 12px; font-size: 13px; }}
  .card-body {{ padding: 9px 11px 11px; font-size: 12px; display: flex; flex-direction: column; gap: 4px; }}
  .q {{ color: #d8e5f3; font-weight: 500; }}
  .note {{ color: var(--mint); font-size: 11px; }}
  .meta-line {{ display: flex; justify-content: space-between; color: var(--muted); font-size: 11px; }}
  .legend, .ue {{ font-size: 11px; color: var(--muted); }}
  .ue {{ color: #93c5fd; }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }}
  .pill {{
    font-size: 10px; padding: 2px 6px; border-radius: 4px;
    background: #1a2434; border: 1px solid var(--line); color: #cbd5e1;
    font-family: Consolas, monospace;
  }}
  section.block {{
    margin-top: 16px; background: var(--panel); border: 1px solid var(--line);
    border-radius: 10px; padding: 14px 16px;
  }}
  section.block h2 {{ margin: 0 0 10px; font-size: 15px; display: flex; align-items: center; justify-content: space-between; gap: 10px; }}
  .bar-row {{ display: grid; grid-template-columns: 240px 1fr 80px; gap: 10px; align-items: center; margin: 6px 0; font-size: 12px; }}
  .bar-lbl {{ font-family: Consolas, monospace; color: #cbd5e1; }}
  .bar-track {{ height: 14px; background: #0a0f18; border-radius: 4px; overflow: hidden; border: 1px solid #1d2a3d; }}
  .bar-fill {{ height: 100%; border-radius: 3px; }}
  .bar-fill.msaa {{ background: var(--orange); }}
  .bar-fill.depth {{ background: var(--blue); }}
  .bar-fill.color {{ background: var(--mint); }}
  .bar-val {{ font-family: Consolas, monospace; text-align: right; }}
  input.search {{
    background: #0a0f18; border: 1px solid var(--line); color: var(--text);
    border-radius: 6px; padding: 5px 10px; font-size: 12px; width: 240px;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 8px; }}
  th, td {{ border-bottom: 1px solid #1e293b; padding: 6px 8px; text-align: left; }}
  th {{ color: var(--muted); font-weight: 600; background: var(--panel2); }}
  td.num {{ color: var(--gold); }}
  /* Lightbox / A-B Comparator */
  .modal {{
    position: fixed; inset: 0; background: rgba(4, 7, 12, 0.94); z-index: 9999;
    display: none; flex-direction: column; padding: 14px 18px;
  }}
  .modal.open {{ display: flex; }}
  .modal-top {{
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between;
    padding-bottom: 10px; border-bottom: 1px solid var(--line);
  }}
  .modal-stage {{
    flex: 1; overflow: auto; display: flex; gap: 12px; align-items: flex-start;
    justify-content: center; padding: 14px 0;
  }}
  .pane {{
    background: #090d14; border: 1px solid var(--line); border-radius: 8px;
    padding: 8px; min-width: 280px; flex: 1; max-width: 100%; overflow: auto;
  }}
  .pane.hidden {{ display: none; }}
  .pane-lbl {{ font-size: 11px; color: var(--muted); margin-bottom: 6px; display: flex; justify-content: space-between; }}
  .pane img {{ display: block; transform-origin: top left; max-width: 100%; }}
  .pane.zoomed img {{ max-width: none; }}
  .modal-foot {{ border-top: 1px solid var(--line); padding-top: 8px; font-size: 12px; color: var(--muted); }}
  .toast {{
    position: fixed; bottom: 20px; right: 20px; background: #10382d; color: var(--mint);
    border: 1px solid #2b826a; padding: 8px 14px; border-radius: 6px; font-size: 12px;
    display: none; z-index: 10000;
  }}
  @media print {{
    body {{ background: #fff; color: #111; }}
    .actions, .toolbar, .thumb-hint, .modal, input.search {{ display: none !important; }}
    .card, .kpi, header.top, section.block {{ background: #fff; border-color: #cbd5e1; color: #111; break-inside: avoid; }}
    .muted, .legend, .q, .note, .ue {{ color: #334155 !important; }}
    .grid {{ grid-template-columns: repeat(2, 1fr) !important; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div class="title-block">
      <h1>{html.escape(prof.DISPLAY_NAME, quote=True)} · F8 实时诊断报告 <span class="mono muted" style="font-size:13px;">{html.escape(stamp, quote=True)}</span></h1>
      <div class="sub">导出时间：{html.escape(exported_at, quote=True)} · 数据源：<span class="mono">{html.escape(source, quote=True)}</span> · Present #{addon_present} / Frame #{addon_frame} · 已内嵌 {cap_count} / {len(report_items)} 张缓冲图（单文件离线可分享）</div>
    </div>
    <div class="actions">
      <button class="primary" onclick="downloadCsv()">⬇ 下载 CSV</button>
      <button onclick="downloadJson()">⬇ 下载 JSON</button>
      <button onclick="copyMarkdown()">📋 复制 Markdown 摘要</button>
      <button onclick="window.print()">🖨 打印 / 存为 PDF</button>
    </div>
  </header>

  <div class="kpi-grid">
    <div class="kpi">
      <div class="k-lbl">分辨率与超分缩放</div>
      <div class="k-val mono">{fw}×{fh}</div>
      <div class="k-sub">输出 {ow}×{oh} · 缩放 {up:.1f}%</div>
    </div>
    <div class="kpi">
      <div class="k-lbl">帧耗时与吞吐</div>
      <div class="k-val mono">{fms:.1f} ms</div>
      <div class="k-sub">{fps:.1f} FPS · Addon GPU {agpu:.3f} ms</div>
    </div>
    <div class="kpi">
      <div class="k-lbl">Draw / Dispatch</div>
      <div class="k-val mono">{draws_total} / {disp}</div>
      <div class="k-sub">{draw_sub}</div>
    </div>
    <div class="kpi">
      <div class="k-lbl">RT 与 3D 体积显存</div>
      <div class="k-val mono">{rt_mb:.1f} MB</div>
      <div class="k-sub">{rt_cnt} 张 RT · 3D {p3_cnt} 张 ({p3_mb:.1f} MB)</div>
    </div>
    {kpi5_html}
    {kpi6_html}
  </div>

  <div class="toolbar">
    <div class="tabs">
      <button class="tab active" data-filter="ALL" onclick="setGroup('ALL', this)">全部 ({len(report_items)})</button>
      {group_tabs_html}
    </div>
    <div class="toggles">
      <button id="btn-cols" onclick="toggleCols()">切换 4 列总览</button>
      <button id="btn-near" onclick="toggleNearest()">像素锐化 (Nearest)</button>
    </div>
  </div>

  <div class="grid" id="card-grid">
    {''.join(cards_html)}
  </div>

  <section class="block">
    <h2><span>RT 显存 Top 榜单</span><span class="muted" style="font-size:11px;">橙=MSAA · 蓝=Depth · 绿=Color RT</span></h2>
    {rt_bars_html}
    <div style="margin-top:10px;" class="pills">{vol_chips}</div>
  </section>

  <section class="block">
    <h2>
      <span>完整 39 项量化指标</span>
      <input class="search" type="search" id="metric-search" placeholder="筛选指标名或说明..." oninput="filterMetrics()" />
    </h2>
    <table id="metric-table">
      <thead><tr><th>指标</th><th>数值</th><th>单位</th><th>说明</th></tr></thead>
      <tbody>{t_rows}</tbody>
    </table>
  </section>
</div>

<div class="modal" id="lightbox" onclick="if(event.target===this) closeLightbox()">
  <div class="modal-top">
    <div>
      <strong id="lb-title"></strong>
      <span class="muted" id="lb-sub" style="margin-left:8px;font-size:12px;"></span>
    </div>
    <div class="actions">
      <button onclick="stepLightbox(-1)">← 上一项</button>
      <button onclick="stepLightbox(1)">下一项 →</button>
      <button onclick="setZoom(1)">1x</button>
      <button onclick="setZoom(2)">2x</button>
      <button onclick="setZoom(4)">4x</button>
      <button onclick="toggleNearest()">Nearest</button>
      <label class="btn" title="纯本地 FileReader 加载，不会上传到任何服务器">
        对比自研/UE截图
        <input type="file" accept="image/*" style="display:none" onchange="loadCompareFile(this)" />
      </label>
      <button onclick="clearCompare()" id="btn-clr-cmp" style="display:none">关闭对比</button>
      <button onclick="closeLightbox()">关闭 (Esc)</button>
    </div>
  </div>
  <div class="modal-stage" ondragover="event.preventDefault()" ondrop="handleDrop(event)">
    <div class="pane" id="pane-a">
      <div class="pane-lbl"><span>COD HQ 捕获缓冲</span><span id="lb-meta-a" class="mono"></span></div>
      <img id="lb-img-a" alt="COD Buffer" />
    </div>
    <div class="pane hidden" id="pane-b">
      <div class="pane-lbl"><span>自研 / UE 本地对比截图（可拖入图片替换）</span><span id="lb-meta-b" class="mono"></span></div>
      <img id="lb-img-b" alt="Compare Screenshot" />
    </div>
  </div>
  <div class="modal-foot" id="lb-foot"></div>
</div>

<div class="toast" id="toast"></div>

<script>
const REPORT_DATA = {embedded_json};
let lbIdx = 0;
let lbZoom = 1;

function showToast(msg) {{
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(window.__tToast);
  window.__tToast = setTimeout(() => el.style.display = 'none', 2600);
}}

function setGroup(grp, btn) {{
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
  document.querySelectorAll('.card').forEach(c => {{
    if (grp === 'ALL' || c.dataset.group === grp) c.classList.remove('hidden');
    else c.classList.add('hidden');
  }});
}}

function toggleCols() {{
  const g = document.getElementById('card-grid');
  const b = document.getElementById('btn-cols');
  g.classList.toggle('cols4');
  b.textContent = g.classList.contains('cols4') ? '切换 2 列详图' : '切换 4 列总览';
}}

function toggleNearest() {{
  document.body.classList.toggle('nearest');
  document.getElementById('btn-near').classList.toggle('active', document.body.classList.contains('nearest'));
}}

function filterMetrics() {{
  const q = document.getElementById('metric-search').value.trim().toLowerCase();
  document.querySelectorAll('#metric-table tbody tr').forEach(tr => {{
    tr.style.display = (!q || tr.textContent.toLowerCase().includes(q)) ? '' : 'none';
  }});
}}

function downloadBlob(name, text, mime) {{
  const blob = new Blob([text], {{ type: mime }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}}

function downloadCsv() {{
  const esc = v => '"' + String(v ?? '').replace(/"/g, '""') + '"';
  const rows = [['metric','value','unit','note'].join(',')];
  REPORT_DATA.metrics.forEach(r => rows.push([esc(r.metric), esc(r.value), esc(r.unit), esc(r.note)].join(',')));
  downloadBlob('metrics_' + REPORT_DATA.stamp + '.csv', '\\uFEFF' + rows.join('\\r\\n'), 'text/csv;charset=utf-8');
  showToast('已下载 CSV 指标表');
}}

function downloadJson() {{
  downloadBlob('metrics_' + REPORT_DATA.stamp + '.json', JSON.stringify(REPORT_DATA, null, 2), 'application/json;charset=utf-8');
  showToast('已下载 JSON 数据');
}}

function copyMarkdown() {{
  const p = REPORT_DATA.perf || {{}};
  const lines = [
    `# COD HQ F8 性能诊断摘要 (${{REPORT_DATA.stamp}})`,
    `- 导出时间: ${{REPORT_DATA.exported_at}} | Present #${{REPORT_DATA.addon_present}} / Frame #${{REPORT_DATA.addon_frame}}`,
    `- 分辨率: ${{p.full_w||0}}x${{p.full_h||0}} -> ${{p.out_w||0}}x${{p.out_h||0}} (${{p.upscale_pct||0}}%)`,
    `- 帧耗时: ${{p.frame_ms||0}} ms (${{p.fps||0}} FPS) | Addon GPU: ${{p.addon_gpu_ms||0}} ms`,
    `- Draw: ${{((p.draws||0)+(p.draws_indexed||0)+(p.indirect||0))}} (S:${{p.shadow_draws||0}} Pre:${{p.prepass_draws||0}} Opq:${{p.opaque_draws||0}} Trn:${{p.trans_draws||0}}) | Dispatch: ${{p.dispatches||0}}`,
    `- RT 显存: ${{p.rt_vram_mb||0}} MB (${{p.rt_count||0}} 张) | 3D 体积: ${{p.probe_3d_vram_mb||0}} MB (${{p.probe_3d_count||0}} 张)`,
    `- 微三角占比: ${{p.micro_tri_pct||0}}% | Cluster: ${{p.visible_clusters||0}} | MSAA 边缘: ${{p.msaa_edge_pct||0}}% | VRS 降率: ${{p.vrs_coarse_pct||0}}% | MV p50/p99: ${{p.vel_p50_px||0}}/${{p.vel_p99_px||0}} px`,
  ];
  const txt = lines.join('\\n');
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(txt).then(() => showToast('已复制 Markdown 摘要'));
  }} else {{
    downloadBlob('summary_' + REPORT_DATA.stamp + '.md', txt, 'text/markdown;charset=utf-8');
    showToast('剪贴板不可用，已下载 .md 文件');
  }}
}}

function renderLightbox() {{
  const it = REPORT_DATA.items[lbIdx];
  if (!it) return;
  document.getElementById('lb-title').textContent = it.num + '  ' + it.name + ' / ' + it.english;
  document.getElementById('lb-sub').textContent = it.status + ' · ' + it.group_label;
  document.getElementById('lb-meta-a').textContent = (it.w && it.h) ? `${{it.w}}x${{it.h}} fmt${{it.format}}` : '规格卡';
  const imgA = document.getElementById('lb-img-a');
  const cardEl = document.querySelector(`.card[data-idx="${{lbIdx}}"] img`);
  imgA.src = cardEl ? cardEl.src : '';
  document.getElementById('lb-foot').textContent = `${{it.question}}  |  色标: ${{it.legend}}  |  UE对标: ${{it.ue}}`;
  setZoom(lbZoom);
}}

function openLightbox(idx) {{
  lbIdx = idx;
  lbZoom = 1;
  document.getElementById('lightbox').classList.add('open');
  renderLightbox();
}}

function closeLightbox() {{
  document.getElementById('lightbox').classList.remove('open');
}}

function stepLightbox(d) {{
  const n = REPORT_DATA.items.length;
  lbIdx = (lbIdx + d + n) % n;
  renderLightbox();
}}

function setZoom(z) {{
  lbZoom = z;
  const pa = document.getElementById('pane-a');
  const pb = document.getElementById('pane-b');
  const ia = document.getElementById('lb-img-a');
  const ib = document.getElementById('lb-img-b');
  [pa, pb].forEach(p => p.classList.toggle('zoomed', z > 1));
  ia.style.width = (z > 1 && ia.naturalWidth) ? (ia.naturalWidth * z) + 'px' : '';
  ib.style.width = (z > 1 && ib.naturalWidth) ? (ib.naturalWidth * z) + 'px' : '';
}}

function applyCompareDataUrl(name, url) {{
  document.getElementById('pane-b').classList.remove('hidden');
  document.getElementById('btn-clr-cmp').style.display = 'inline-block';
  document.getElementById('lb-meta-b').textContent = name;
  document.getElementById('lb-img-b').src = url;
  setZoom(lbZoom);
}}

function loadCompareFile(input) {{
  const f = input.files && input.files[0];
  if (!f) return;
  const r = new FileReader();
  r.onload = () => applyCompareDataUrl(f.name, r.result);
  r.readAsDataURL(f);
}}

function handleDrop(ev) {{
  ev.preventDefault();
  const f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
  if (!f || !f.type.startsWith('image/')) return;
  const r = new FileReader();
  r.onload = () => applyCompareDataUrl(f.name, r.result);
  r.readAsDataURL(f);
}}

function clearCompare() {{
  document.getElementById('pane-b').classList.add('hidden');
  document.getElementById('btn-clr-cmp').style.display = 'none';
  document.getElementById('lb-img-b').src = '';
}}

document.addEventListener('keydown', ev => {{
  if (!document.getElementById('lightbox').classList.contains('open')) return;
  if (ev.key === 'Escape') closeLightbox();
  else if (ev.key === 'ArrowLeft') stepLightbox(-1);
  else if (ev.key === 'ArrowRight') stepLightbox(1);
}});
</script>
</body>
</html>
"""


def export_html_report(state_path=None, out_dir=None, dst_path=None, tag=None) -> Path:
    """Export a single self-contained HTML report (defaults to Desktop)."""
    st_path = _resolve_state_path(state_path)
    st = json.loads(st_path.read_text(encoding='utf-8'))
    stamp = tag or time.strftime('%Y%m%d_%H%M%S')
    exported_at = time.strftime('%Y-%m-%d %H:%M:%S')
    html_text = build_html_report(st, st_path.parent, exported_at, stamp)
    if dst_path is not None:
        out_file = Path(dst_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
    else:
        prof = _profile_for_state(st)
        target_dir = Path(out_dir) if out_dir else default_desktop_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        out_file = target_dir / f'{prof.REPORT_PREFIX}_{stamp}.html'
    tmp = out_file.with_suffix('.html.tmp')
    tmp.write_text(html_text, encoding='utf-8')
    tmp.replace(out_file)
    return out_file


def export_snapshot(state_path=None, out_root=None, tag=None) -> Path:
    """Export full snapshot folder: raw PNGs + metrics.json + metrics.csv + report.html."""
    st_path = _resolve_state_path(state_path)
    st_dir = st_path.parent
    st = json.loads(st_path.read_text(encoding='utf-8'))

    stamp = tag or time.strftime('%Y%m%d_%H%M%S')
    exported_at = time.strftime('%Y-%m-%d %H:%M:%S')
    dst = (Path(out_root) if out_root else DEFAULT_OUT_ROOT) / stamp
    dst.mkdir(parents=True, exist_ok=True)

    copied = []
    for k, ent in (st.get('items') or {}).items():
        fn = ent.get('file')
        if not fn:
            continue
        src_img = st_dir / fn
        if src_img.is_file():
            out_name = f'item_{int(k):02d}_{src_img.name}'
            shutil.copy2(src_img, dst / out_name)
            copied.append(out_name)

    html_text = build_html_report(st, st_dir, exported_at, stamp)
    report_path = dst / 'report.html'
    report_path.write_text(html_text, encoding='utf-8')
    latest_path = dst.parent / 'latest_report.html'
    latest_tmp = latest_path.with_suffix('.html.tmp')
    latest_tmp.write_text(html_text, encoding='utf-8')
    latest_tmp.replace(latest_path)

    perf = dict(st.get('perf') or {})
    meta = {
        'source': st.get('source', ''),
        'addon_frame': st.get('addon_frame', 0),
        'addon_present': st.get('addon_present', 0),
        'exported_at': exported_at,
        'png_count': len(copied),
        'png_files': copied,
        'html_report': 'report.html',
        'perf': perf,
    }
    (dst / 'metrics.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')

    prof = _profile_for_state(st)
    active_meta = prof.METRIC_META if prof.NAME == 'df_ue4' else METRIC_META
    with open(dst / 'metrics.csv', 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['metric', 'value', 'unit', 'note'])
        for key, unit, note in active_meta:
            w.writerow([key, perf.get(key, ''), unit, note])

    return dst


def main():
    ap = argparse.ArgumentParser(description='Export COD HQ F8 snapshot or standalone HTML report.')
    ap.add_argument('--state', default='', help='Path to live_buffers/state.json')
    ap.add_argument('--out-root', default='', help='Snapshot root directory (for full snapshot mode)')
    ap.add_argument('--out-dir', default='', help='Output directory for single-file HTML mode')
    ap.add_argument('--tag', default='', help='Optional snapshot/report tag')
    ap.add_argument('--desktop', action='store_true', help='Export standalone HTML directly to Desktop')
    ap.add_argument('--open', action='store_true', help='Open generated HTML report in default browser')
    args = ap.parse_args()

    state_arg = args.state or None
    tag_arg = args.tag or None
    if args.desktop or args.out_dir:
        out_html = export_html_report(state_path=state_arg, out_dir=(args.out_dir or None), tag=tag_arg)
        print(out_html)
    else:
        dst = export_snapshot(state_path=state_arg, out_root=(args.out_root or None), tag=tag_arg)
        out_html = dst / 'report.html'
        print(out_html)

    if args.open and out_html.is_file() and os.name == 'nt':
        os.startfile(str(out_html))
    return 0


if __name__ == '__main__':
    sys.exit(main())
