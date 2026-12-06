"""Local browser gallery for a single interactive download batch."""
from concurrent.futures import Future, InvalidStateError, TimeoutError
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import select
import sys
import threading
from urllib.parse import urlsplit
import webbrowser

from comic_metadata import classify_title, listing_key, title_metadata
from covers import CoverStore
from listing_details import parse_listing
from bs4 import BeautifulSoup
import requests
from run_presets import save_preset


def generate_gallery_html(results, queries, origins, preset, owned, owned_metadata):
    """Render the combined selection with stable, one-based download indices."""
    query = ' · '.join(queries)
    filter_type = preset.get('type', 'all')
    cards_html = ""
    counts = {'all': len(results), 'single': 0, 'collection': 0}
    metadata = {}
    for idx, (title, url, img_url) in enumerate(results, start=1):
        loading = 'eager' if idx <= 12 else 'lazy'
        img_tag = (f'<img src="/covers/{idx}" alt="{escape(title, quote=True)}" '
                   f'loading="{loading}" decoding="async" '
                   'onload="coverLoaded(this)" onerror="coverFailed(this)">')
        card_type = classify_title(title)
        meta = title_metadata(title)
        key = listing_key(url)
        meta['owned'] = key in owned
        meta['query'] = origins[key]
        metadata[str(idx)] = meta
        counts[card_type] += 1
        type_badge = (
            '<span class="type-badge type-single">Issue</span>' if card_type == 'single'
            else '<span class="type-badge type-collection">Collection</span>'
        )
        cards_html += f"""
        <div class="card" data-index="{idx}" data-type="{card_type}" onclick="toggleCard(this, {idx})">
            <div class="number-badge">#{idx}</div>
            <div class="select-badge">+</div>
            <div class="card-img-container">
                {type_badge}
                {img_tag}
                <div class="cover-status" role="status">
                    <span>Loading cover…</span>
                    <button class="btn" type="button" hidden onclick="retryCover(event, this)">Retry cover</button>
                </div>
            </div>
            <div class="card-info">
                <p class="card-title">{escape(title)}</p>
                <p class="card-meta">{escape(meta['years'])}</p>
                <div class="listing-info" onclick="event.stopPropagation()">
                    <p class="collected" hidden></p>
                    <div class="synopsis"></div>
                    <p class="edition-info"></p>
                    <p class="detail-status">Loading listing details…</p>
                    <button class="detail-retry" type="button" hidden>Retry details</button>
                    <label class="source-label">Download source
                        <select class="source-choice" aria-label="Download source for {escape(title, quote=True)}">
                            <option value="">Default (automatic)</option>
                        </select>
                    </label>
                </div>
                {'<p class="owned-badge">Downloaded</p>' if meta['owned'] else ''}
            </div>
        </div>"""

    n_single = counts['single']
    n_collection = counts['collection']
    escaped_query = escape(query, quote=True)
    metadata_json = json.dumps(metadata).replace('<', '\\u003c')
    initial_filter = json.dumps(filter_type if filter_type in counts else 'all')
    organizer_script = (Path(__file__).resolve().parent / 'gallery.js').read_text(encoding='utf-8')
    run_script = (Path(__file__).resolve().parent / 'run_tools.js').read_text(encoding='utf-8')
    preset_json = json.dumps(preset or {}).replace('<', '\\u003c')
    query_json = json.dumps(queries).replace('<', '\\u003c')
    owned_json = json.dumps(owned_metadata).replace('<', '\\u003c')

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Comic Selection: {escaped_query}</title>
  <style>
    :root {{
      --bg-primary: #0f172a;
      --bg-secondary: #1e293b;
      --bg-tertiary: #334155;
      --accent-color: #3b82f6;
      --accent-hover: #2563eb;
      --success-color: #10b981;
      --success-hover: #059669;
      --text-primary: #f8fafc;
      --text-secondary: #94a3b8;
      --border-color: #334155;
      --card-shadow: 0 10px 15px -3px rgba(0,0,0,0.3), 0 4px 6px -4px rgba(0,0,0,0.3);
    }}

    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    
    body {{
      background-color: var(--bg-primary);
      color: var(--text-primary);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }}

    header {{
      position: sticky;
      top: 0;
      background: rgba(15, 23, 42, 0.8);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--border-color);
      padding: 16px 24px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      z-index: 100;
      box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1);
    }}

    .logo-container {{
      display: flex;
      flex-direction: column;
      gap: 2px;
    }}

    h1 {{
      font-size: 1.25rem;
      font-weight: 700;
      margin: 0;
      background: linear-gradient(135deg, #60a5fa, #3b82f6);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }}

    .subtitle {{
      font-size: 0.75rem;
      color: var(--text-secondary);
    }}

    .controls {{
      display: flex;
      gap: 12px;
      align-items: center;
    }}

    .filter-tabs {{
      display: flex;
      gap: 6px;
      align-items: center;
    }}

    .filter-tab {{
      background: var(--bg-tertiary);
      color: var(--text-secondary);
      border: 1px solid var(--border-color);
      border-radius: 20px;
      padding: 5px 14px;
      font-size: 0.78rem;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.18s ease;
      display: inline-flex;
      align-items: center;
      gap: 5px;
      white-space: nowrap;
    }}

    .filter-tab .tab-count {{
      background: rgba(255,255,255,0.1);
      border-radius: 10px;
      padding: 1px 7px;
      font-size: 0.7rem;
    }}

    .filter-tab:hover {{
      background: #475569;
      color: var(--text-primary);
    }}

    .filter-tab.active {{
      background: linear-gradient(135deg, var(--accent-color), #2563eb);
      color: #fff;
      border-color: transparent;
    }}

    .filter-tab.active .tab-count {{
      background: rgba(255,255,255,0.22);
    }}

    .select-count {{
      font-size: 0.875rem;
      color: var(--text-secondary);
      font-weight: 600;
      margin-right: 8px;
    }}

    .type-badge {{
      position: absolute;
      bottom: 8px;
      left: 8px;
      font-size: 0.65rem;
      font-weight: 700;
      padding: 2px 7px;
      border-radius: 4px;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      pointer-events: none;
    }}

    .listing-info {{ font-size: .8rem; line-height: 1.45; cursor: auto; }}
    .listing-info p, .listing-info details {{ margin-top: .45rem; }}
    .edition-info, .detail-status {{ color: var(--text-secondary); }}
    .listing-info summary, .detail-retry, .source-choice {{ cursor: pointer; }}
    .synopsis p {{ white-space: pre-line; }}
    .source-label {{ display: none; }}
    .selected .source-label {{ display: grid; margin-top: .65rem; gap: .25rem; }}
    .source-choice {{ width: 100%; min-width: 0; padding: .3rem; }}
    .number-badge, .select-badge, .type-badge {{ z-index: 1; }}
    .selected-list li {{ flex-wrap: wrap; }}
    .type-single {{
      background: rgba(59, 130, 246, 0.85);
      color: #fff;
    }}

    .type-collection {{
      background: rgba(168, 85, 247, 0.85);
      color: #fff;
    }}

    .card.hidden {{
      display: none;
    }}

    .btn {{
      background-color: var(--bg-tertiary);
      color: var(--text-primary);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      padding: 8px 16px;
      font-size: 0.875rem;
      font-weight: 600;
      cursor: pointer;
      transition: all 0.2s ease;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }}

    .btn:hover {{
      background-color: #475569;
      border-color: #475569;
    }}

    .btn-primary {{
      background: linear-gradient(135deg, var(--accent-color), #2563eb);
      border: none;
    }}

    .btn-primary:hover {{
      background: linear-gradient(135deg, var(--accent-hover), #1d4ed8);
    }}

    .btn-primary:disabled {{
      background: #334155;
      color: #64748b;
      cursor: not-allowed;
    }}

    .container {{
      max-width: 1400px;
      margin: 0 auto;
      padding: 24px;
      flex-grow: 1;
      width: 100%;
    }}

    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
      gap: 20px;
    }}

    .card {{
      background-color: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      overflow: hidden;
      position: relative;
      cursor: pointer;
      transition: transform 0.2s cubic-bezier(0.4, 0, 0.2, 1), border-color 0.2s ease, box-shadow 0.2s ease;
      box-shadow: var(--card-shadow);
    }}

    .card:hover {{
      transform: translateY(-4px);
      border-color: var(--accent-color);
      box-shadow: 0 20px 25px -5px rgba(0,0,0,0.4), 0 8px 10px -6px rgba(0,0,0,0.4);
    }}

    .card.selected {{
      border-color: var(--success-color);
      box-shadow: 0 0 0 2px var(--success-color), 0 20px 25px -5px rgba(0,0,0,0.4);
    }}

    .card-img-container {{
      position: relative;
      width: 100%;
      aspect-ratio: 2/3;
      background-color: #0f172a;
    }}

    .card img {{
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }}

    .cover-status {{
      position: absolute;
      inset: 0;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 12px;
      background: var(--bg-primary);
      color: var(--text-secondary);
      font-size: 0.85rem;
    }}

    .cover-status[hidden], .cover-status button[hidden] {{ display: none; }}

    header {{ flex-wrap: wrap; gap: 14px; }}
    .controls {{ flex-wrap: wrap; }}
    .search-tools {{ padding: 20px 24px 0; }}
    .search-fields {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }}
    .search-fields label {{ display: flex; flex-direction: column; gap: 6px; font-size: 0.8rem; color: var(--text-secondary); }}
    .search-fields input, .search-fields select {{ width: 100%; padding: 9px; border-radius: 6px; border: 1px solid var(--border-color); background: var(--bg-secondary); color: var(--text-primary); }}
    .search-note, .card-meta {{ font-size: 0.78rem; color: var(--text-secondary); margin-top: 10px; }}
    .search-summary {{ display: flex; flex-wrap: wrap; gap: 16px; align-items: center; margin-top: 14px; }}
    .series-section {{ margin-bottom: 32px; }}
    .series-heading {{ display: flex; flex-wrap: wrap; gap: 12px; justify-content: space-between; align-items: center; padding-bottom: 12px; }}
    .series-heading h2 {{ font-size: 1.1rem; }}
    .series-heading p {{ color: var(--text-secondary); font-size: 0.8rem; margin-top: 5px; }}
    #empty-results {{ padding: 40px 0; text-align: center; color: var(--text-secondary); }}
    .owned-badge {{ color: var(--success-color); font-size: 0.8rem; margin-top: 8px; }}
    .run-panel {{ margin-top: 16px; padding: 16px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-secondary); }}
    .run-panel h2 {{ font-size: 1rem; margin-bottom: 10px; }}
    #overlap-report {{ color: #fbbf24; margin: 12px 0; font-size: 0.85rem; }}
    #run-report, #preset-status {{ white-space: pre-line; margin-top: 12px; color: var(--text-secondary); font-size: 0.85rem; }}
    [hidden] {{ display: none !important; }}

    .number-badge {{
      position: absolute;
      top: 12px;
      left: 12px;
      background: rgba(15, 23, 42, 0.75);
      backdrop-filter: blur(4px);
      color: var(--text-primary);
      font-size: 0.75rem;
      font-weight: 700;
      padding: 4px 8px;
      border-radius: 6px;
      border: 1px solid var(--border-color);
    }}

    .select-badge {{
      position: absolute;
      top: 12px;
      right: 12px;
      background: var(--success-color);
      color: white;
      width: 24px;
      height: 24px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 0.875rem;
      font-weight: 700;
      box-shadow: 0 2px 4px rgba(0,0,0,0.2);
      opacity: 0;
      transform: scale(0.8);
      transition: all 0.2s cubic-bezier(0.34, 1.56, 0.64, 1);
    }}

    .card.selected .select-badge {{
      opacity: 1;
      transform: scale(1);
    }}

    .card-info {{
      padding: 12px;
    }}

    .card-title {{
      font-size: 0.8rem;
      font-weight: 600;
      line-height: 1.4;
      color: var(--text-primary);
      margin: 0;
      display: -webkit-box;
      -webkit-line-clamp: 2;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }}

    /* Modal styling */
    .modal-backdrop {{
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      bottom: 0;
      background: rgba(15, 23, 42, 0.7);
      backdrop-filter: blur(8px);
      -webkit-backdrop-filter: blur(8px);
      z-index: 1000;
      display: flex;
      align-items: center;
      justify-content: center;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s ease;
    }}

    .modal-backdrop.open {{
      opacity: 1;
      pointer-events: auto;
    }}

    .modal {{
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 16px;
      width: 90%;
      max-width: 500px;
      max-height: 80vh;
      box-shadow: 0 25px 50px -12px rgba(0,0,0,0.5);
      display: flex;
      flex-direction: column;
      transform: scale(0.95);
      transition: transform 0.2s cubic-bezier(0.34, 1.56, 0.64, 1);
    }}

    .modal-backdrop.open .modal {{
      transform: scale(1);
    }}

    .modal-header {{
      padding: 20px 24px 16px;
      border-bottom: 1px solid var(--border-color);
    }}

    .modal-title {{
      margin: 0;
      font-size: 1.15rem;
      font-weight: 700;
    }}

    .modal-body {{
      padding: 20px 24px;
      overflow-y: auto;
      flex-grow: 1;
    }}

    .selected-list {{
      list-style: none;
      padding: 0;
      margin: 0;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}

    .selected-list li {{
      padding: 10px 14px;
      background: var(--bg-primary);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      font-size: 0.85rem;
      color: var(--text-primary);
      display: flex;
      align-items: center;
      gap: 8px;
    }}

    .modal-footer {{
      padding: 16px 24px 20px;
      border-top: 1px solid var(--border-color);
      display: flex;
      justify-content: flex-end;
      gap: 12px;
    }}
  </style>
</head>
<body>
  <header>
    <div class="logo-container">
      <h1>Comic Covers Selection</h1>
      <div class="subtitle">Search: "{escaped_query}"</div>
    </div>
    <div class="filter-tabs">
      <button class="filter-tab active" id="tab-all" onclick="setFilter('all')">All <span class="tab-count">{len(results)}</span></button>
      <button class="filter-tab" id="tab-single" onclick="setFilter('single')">Single Issues <span class="tab-count">{n_single}</span></button>
      <button class="filter-tab" id="tab-collection" onclick="setFilter('collection')">Collections <span class="tab-count">{n_collection}</span></button>
    </div>
    <div class="controls">
      <span class="select-count" id="select-count">0 of {len(results)} selected</span>
      <button class="btn" onclick="selectAll()">Select visible</button>
      <button class="btn" onclick="selectMissing()">Select missing</button>
      <button class="btn" onclick="clearSelection()">Clear</button>
      <button class="btn btn-primary" id="download-btn" disabled onclick="openConfirmation()">Download Selected</button>
    </div>
  </header>

  <section class="search-tools" aria-label="Find a comic run">
    <div class="search-fields">
      <label>Series<select id="series-filter" onchange="applyFilters()"><option value="">All series</option></select></label>
      <label>Title / writer keywords<input id="title-filter" type="search" placeholder="Filter these results" oninput="applyFilters()"></label>
      <label>Exclude keywords<input id="exclude-filter" type="search" placeholder="Comma-separated, e.g. annual, special" oninput="applyFilters()"></label>
      <label>From year<input id="year-from" type="number" min="1900" max="2099" placeholder="Any" oninput="applyFilters()"></label>
      <label>Through year<input id="year-to" type="number" min="1900" max="2099" placeholder="Any" oninput="applyFilters()"></label>
      <label>From issue<input id="issue-from" type="number" min="0" step="any" placeholder="Any" oninput="applyFilters()"></label>
      <label>Through issue<input id="issue-to" type="number" min="0" step="any" placeholder="Any" oninput="applyFilters()"></label>
      <label>Group by<select id="group-by" onchange="applyFilters()"><option value="search">Search title</option><option value="series">Series</option><option value="year">Year</option><option value="none">No grouping</option></select></label>
      <label>Sort<select id="sort-by" onchange="applyFilters()"><option value="reading">Year, then issue / volume</option><option value="issue">Issue / volume number</option><option value="newest">Newest year first</option><option value="title">Title</option></select></label>
    </div>
    <div class="search-summary">
      <span id="results-summary" role="status" aria-live="polite"></span>
      <label><input id="include-undated" type="checkbox" onchange="applyFilters()"> Include unknown years in year filters</label>
      <label><input id="hide-owned" type="checkbox" onchange="applyFilters()"> Hide downloaded</label>
      <button class="btn" onclick="resetFilters()">Reset filters</button>
    </div>
    <p class="search-note">Choose a series, year range and issue range, then Select visible. Years and series are inferred from listing titles; year ranges match when they overlap. Issue ranges include overlapping bundles. Writer keywords only match names in titles.</p>
    <div class="run-panel">
      <h2>Check this run</h2>
      <div class="controls">
        <button class="btn" onclick="checkRun()">Check completeness</button>
        <button class="btn" onclick="preferSelection('collection')">Prefer collections</button>
        <button class="btn" onclick="preferSelection('single')">Prefer singles</button>
      </div>
      <p class="search-note">Choose a series, use year filters to distinguish runs, and enter an integer From issue / Through issue range. Bundles count only when their issue range is explicit. Unnumbered trades, annuals, and specials may need manual review.</p>
      <p id="run-report" role="status"></p>
    </div>
    <div class="run-panel">
      <h2>Save these filters as a run preset</h2>
      <div class="search-fields">
        <label>Preset name<input id="preset-name" placeholder="My run"></label>
        <label>Output format<select id="output-format"><option value="pdf">PDF</option><option value="cbz">CBZ</option><option value="cbr">CBR</option><option value="zip">ZIP</option><option value="native">Native</option></select></label>
        <label>Download folder<input id="download-dest" value="./downloads"></label>
      </div>
      <button class="btn" style="margin-top:12px" onclick="saveRunPreset()">Save preset</button>
      <p id="preset-status" role="status">Reopen a saved preset with: python cli.py --preset "name"</p>
    </div>
  </section>

  <div class="container">
    <p id="empty-results" hidden>No matching comics. Try a wider year or issue range.</p>
    <div id="results">{cards_html}</div>
  </div>

  <div class="modal-backdrop" id="modal-backdrop">
    <div class="modal">
      <div class="modal-header">
        <h2 class="modal-title">Confirm Download</h2>
      </div>
      <div class="modal-body">
        <p style="margin-bottom: 16px; color: var(--text-secondary); font-size: 0.9rem;">You have selected the following comics to download. Please confirm to proceed:</p>
        <ul class="selected-list" id="selected-list"></ul>
        <p id="overlap-report" role="status"></p>
      </div>
      <div class="modal-footer">
        <button class="btn" id="cancel-btn" onclick="closeConfirmation()">Cancel / Edit</button>
        <button class="btn btn-primary" id="confirm-btn" onclick="confirmDownload()">Confirm & Download</button>
      </div>
    </div>
  </div>

  <script>
    function coverLoaded(img) {{
      img.style.visibility = 'visible';
      const status = img.parentElement.querySelector('.cover-status');
      if (status) status.hidden = true;
    }}

    function coverFailed(img) {{
      img.style.visibility = 'hidden';
      const status = img.parentElement.querySelector('.cover-status');
      if (!status) return;
      status.hidden = false;
      status.querySelector('span').textContent = 'Cover unavailable';
      status.querySelector('button').hidden = false;
    }}

    function retryCover(event, button) {{
      event.stopPropagation();
      const status = button.parentElement;
      const img = status.parentElement.querySelector('img');
      status.querySelector('span').textContent = 'Loading cover…';
      button.hidden = true;
      img.src = img.src.split('?')[0] + '?retry=' + Date.now();
    }}

    // Images can complete before this script executes (especially cached ones).
    document.querySelectorAll('.card img').forEach(img => {{
      if (img.complete) {{
        if (img.naturalWidth > 0) coverLoaded(img);
        else coverFailed(img);
      }}
    }});

    const selectedIndices = new Set();
    const totalResults = {len(results)};
    let activeFilter = {initial_filter};
    const comicMetadata = {metadata_json};
    const ownedMetadata = {owned_json};
    const initialPreset = {preset_json};
    const searchQueries = {query_json};
    const chosenSources = new Map();

    function visibleCards() {{
      return Array.from(document.querySelectorAll('.card:not(.hidden)'));
    }}

    function updateHeader() {{
      const count = selectedIndices.size;
      const hiddenSelected = document.querySelectorAll('.card.hidden.selected').length;
      document.getElementById('select-count').innerText = `${{count}} selected${{hiddenSelected ? ` (${{hiddenSelected}} hidden by filters)` : ''}}`;
      document.getElementById('download-btn').disabled = count === 0;
      updateOverlapReport();
    }}

    function setFilter(type) {{
      activeFilter = type;
      // Update tab styles
      ['all','single','collection'].forEach(t => {{
        document.getElementById(`tab-${{t}}`).classList.toggle('active', t === type);
      }});
      applyFilters();
    }}

    function toggleCard(cardElement, index) {{
      if (cardElement.classList.contains('hidden')) return;
      if (selectedIndices.has(index)) {{
        selectedIndices.delete(index);
        cardElement.classList.remove('selected');
      }} else {{
        selectedIndices.add(index);
        cardElement.classList.add('selected');
        loadListing(cardElement);
      }}
      updateHeader();
    }}

    function selectAll() {{
      visibleCards().forEach(card => {{
        const idx = parseInt(card.dataset.index);
        selectedIndices.add(idx);
        card.classList.add('selected');
      }});
      updateHeader();
    }}

    function clearSelection() {{
      document.querySelectorAll('.card').forEach(card => {{
        const idx = parseInt(card.dataset.index);
        selectedIndices.delete(idx);
        card.classList.remove('selected');
      }});
      updateHeader();
    }}

    const modalBackdrop = document.getElementById('modal-backdrop');
    const selectedList = document.getElementById('selected-list');

    function openConfirmation() {{
      if (selectedIndices.size === 0) return;
      
      if (reviewObserver) reviewObserver.disconnect();
      selectedList.innerHTML = '';
      const sorted = Array.from(selectedIndices).sort((a,b) => a-b);
      sorted.forEach(idx => {{
        const card = document.querySelector(`.card[data-index="${{idx}}"]`);
        const title = card.querySelector('.card-title').innerText;
        const li = document.createElement('li');
        li.innerText = `#${{idx}} - ${{title}}`;
        reviewSource(card, li);
        selectedList.appendChild(li);
      }});
      
      modalBackdrop.classList.add('open');
      updateOverlapReport();
    }}

    function closeConfirmation() {{
      modalBackdrop.classList.remove('open');
    }}

    function confirmDownload() {{
      const sorted = Array.from(selectedIndices).sort((a,b) => a-b);
      
      const confirmBtn = document.getElementById('confirm-btn');
      confirmBtn.disabled = true;
      confirmBtn.innerText = 'Sending...';
      
      fetch('/submit', {{
        method: 'POST',
        headers: {{
          'Content-Type': 'application/json',
        }},
        body: JSON.stringify({{ indices: sorted, settings: downloadSettings(), sources: Object.fromEntries(sorted.filter(i => chosenSources.has(i)).map(i => [i, chosenSources.get(i)])) }}),
      }})
      .then(response => response.json())
      .then(data => {{
        if (data.status === 'success') {{
          document.querySelector('.modal-body').innerHTML = `
            <div style="text-align: center; padding: 20px;">
              <h3>Selection Confirmed!</h3>
              <p style="color: var(--text-secondary); margin-top: 8px;">Your batch has been sent to the terminal.</p>
            </div>
          `;
          document.getElementById('cancel-btn').style.display = 'none';
          confirmBtn.innerText = 'Close Tab';
          confirmBtn.disabled = false;
          confirmBtn.onclick = () => window.close();
        }} else {{
          alert(data.message || 'Error sending selection. Please try again.');
          confirmBtn.disabled = false;
          confirmBtn.innerText = 'Confirm & Download';
        }}
      }})
      .catch(err => {{
        console.error(err);
        alert('Error connecting to terminal. Is your Python process still running?');
        confirmBtn.disabled = false;
        confirmBtn.innerText = 'Confirm & Download';
      }});
    }}
    {run_script}
    {organizer_script}
  </script>
</body>
</html>"""
    return html


class GalleryHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, content_type):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/':
            self.reply(200, self.server.html, 'text/html; charset=utf-8')
            return
        match = re.fullmatch(r'/(covers|details)/([0-9]{1,9})', path)
        if not match or not 1 <= int(match[2]) <= len(self.server.results):
            self.send_error(404, 'Unknown comic')
            return
        index = int(match[2])
        if match[1] == 'details':
            try:
                details = self.server.get_details(index)
            except (requests.RequestException, OSError, ValueError):
                self.reply(503, b'Listing details unavailable', 'text/plain')
                return
            public = dict(details, options=[{k: option[k] for k in ('id', 'label', 'kind', 'edition')}
                                            for option in details['options']])
            self.reply(200, json.dumps(public).encode(), 'application/json')
            return
        _, page, thumbnail = self.server.results[index - 1]
        image = self.server.cover_store.get(page, thumbnail)
        if image:
            self.reply(200, image, 'image/jpeg')
        else:
            self.reply(503, b'Cover unavailable. Please retry.', 'text/plain')

    def do_POST(self):
        if self.path not in ('/submit', '/presets'):
            self.send_error(404)
            return
        if (self.headers.get('Origin') != self.server.origin
                or self.headers.get_content_type() != 'application/json'):
            self.send_error(403)
            return
        try:
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 65536:
                raise ValueError('Invalid request size')
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError('Expected a selection object')
            if self.path == '/presets':
                save_preset(dict(data, queries=self.server.queries, series_keys=self.server.series_keys))
            else:
                indices = data.get('indices')
                if not isinstance(indices, list) or not indices or any(
                        type(i) is not int or not 1 <= i <= len(self.server.results) for i in indices):
                    raise ValueError('Choose at least one valid comic')
                settings = data.get('settings')
                if not isinstance(settings, dict) or settings.get('format') not in ('pdf', 'cbz', 'cbr', 'zip', 'native'):
                    raise ValueError('Invalid download format')
                dest = settings.get('dest')
                if not isinstance(dest, str) or not dest.strip():
                    raise ValueError('Enter a download folder')
                overrides = dict(dest=dest.strip(), format=settings['format'])
                choices = self.server.selected_sources(indices, data.get('sources', {}))
                if choices:
                    overrides['sources'] = choices
                self.server.selection.set_result((sorted(set(indices)), overrides))
        except (ValueError, TypeError, OSError, InvalidStateError) as exc:
            self.reply(400, json.dumps(dict(status='error', message=str(exc))).encode(), 'application/json')
            return
        self.reply(200, b'{"status":"success"}', 'application/json')


class GalleryServer(ThreadingHTTPServer):
    def __init__(self, rows, queries, settings, html):
        super().__init__(('127.0.0.1', 0), GalleryHandler)
        self.origin = f'http://127.0.0.1:{self.server_port}'
        self.results = rows
        self.queries = queries
        self.series_keys = settings.get('series_keys', [])
        self.html = html.encode('utf-8')
        self.cover_store = CoverStore(Path(__file__).resolve().parent / '.cover_cache')
        self.selection = Future()
        self.details = {}
        self.detail_locks = [threading.Lock() for _ in rows]
        self.detail_slots = threading.BoundedSemaphore(4)

    def get_details(self, index):
        with self.detail_locks[index - 1]:
            if index not in self.details:
                title, page, _ = self.results[index - 1]
                with self.detail_slots:
                    body, final_url = self.cover_store.fetch_page(page)
                self.details[index] = parse_listing(BeautifulSoup(body, 'html.parser'), final_url, title)
            return self.details[index]

    def selected_sources(self, indices, sources):
        if not isinstance(sources, dict):
            raise ValueError('Invalid download sources')
        choices = {}
        for key, identifier in sources.items():
            index = int(key)
            if index not in indices or index not in self.details:
                raise ValueError('Choose a source from a selected comic')
            details = self.details[index]
            option = next((o for o in details['options'] if o['id'] == identifier), None)
            if not option:
                raise ValueError('Unknown download source for this comic')
            url = self.results[index - 1][1]
            choices[url] = dict(option, variant=option['edition'] if len(details['editions']) > 1 else '')
        return choices


def terminal_ready():
    if os.name == 'nt':
        import msvcrt
        return sys.stdin.isatty() and msvcrt.kbhit()
    try:
        return bool(select.select([sys.stdin], [], [], 0)[0])
    except (OSError, ValueError):
        return False


def browse_covers(rows, queries, origins, settings, owned, history, console):
    """Return a browser submission or the first line of a terminal selection."""
    html = generate_gallery_html(rows, queries, origins, settings, owned, history)
    try:
        server = GalleryServer(rows, queries, settings, html)
    except OSError as exc:
        console.print(f'Could not open the cover gallery ({exc}). Choose issues in the terminal.', markup=False)
        return None, None
    with server:
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        worker.start()
        try:
            url = server.origin + '/'
            try:
                opened = webbrowser.open_new_tab(url)
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                console.print('Could not open a browser tab. Choose issues in the terminal.')
                return None, None
            console.print(f'Cover gallery: {url}', markup=False)
            console.print('Click covers and confirm in the tab, or press Enter here for terminal selection.')
            watch_stdin = True
            while True:
                try:
                    return server.selection.result(timeout=0.12), None
                except TimeoutError:
                    pass
                if watch_stdin and terminal_ready():
                    line = sys.stdin.readline()
                    if not line:
                        watch_stdin = False
                    elif server.selection.cancel():
                        return None, line.strip()
        finally:
            server.shutdown()
            worker.join()
