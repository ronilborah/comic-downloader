function downloadSettings() {
  return {format: document.getElementById('output-format').value || 'pdf',
          dest: document.getElementById('download-dest').value.trim() || './downloads'};
}

function applyInitialPreset() {
  const savedSeries = initialPreset.filters?.['series-filter'];
  if (savedSeries && !seriesOptions.has(savedSeries)) {
    const option = document.createElement('option');
    option.value = savedSeries;
    option.textContent = 'Saved series (absent from these results)';
    document.getElementById('series-filter').append(option);
  }
  const allowed = ['series-filter', 'title-filter', 'exclude-filter', 'year-from', 'year-to',
                   'issue-from', 'issue-to', 'group-by', 'sort-by'];
  allowed.forEach(id => {
    const value = initialPreset.filters?.[id];
    if (value !== undefined && value !== '') document.getElementById(id).value = value;
  });
  if (!initialPreset.filters?.['group-by']) {
    document.getElementById('group-by').value = searchQueries.length > 1 ? 'search' : 'series';
  }
  if (!document.getElementById('sort-by').value) document.getElementById('sort-by').value = 'reading';
  document.getElementById('hide-owned').checked = !!initialPreset.hide_owned;
  document.getElementById('include-undated').checked = !!initialPreset.include_undated;
  document.getElementById('output-format').value = initialPreset.format || 'pdf';
  document.getElementById('download-dest').value = initialPreset.dest || './downloads';
  document.getElementById('preset-name').value = initialPreset.name || '';
  if (initialPreset.type) activeFilter = initialPreset.type;
}

async function saveRunPreset() {
  const filters = {};
  ['series-filter', 'title-filter', 'exclude-filter', 'year-from', 'year-to',
   'issue-from', 'issue-to', 'group-by', 'sort-by'].forEach(id => { filters[id] = document.getElementById(id).value; });
  const status = document.getElementById('preset-status');
  const name = document.getElementById('preset-name').value.trim();
  if (!name) { status.textContent = 'Enter a preset name first.'; return; }
  status.textContent = 'Saving…';
  try {
    const response = await fetch('/presets', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name, type: activeFilter, filters, ...downloadSettings(),
                            include_undated: document.getElementById('include-undated').checked,
                            hide_owned: document.getElementById('hide-owned').checked}),
    });
    const data = await response.json();
    if (!response.ok || data.status !== 'success') throw new Error(data.message || 'Could not save preset');
    status.textContent = `Saved. Reopen with: python cli.py --preset ${JSON.stringify(name)}`;
  } catch (error) { status.textContent = error.message; }
}

function sameRun(left, right) {
  if (left.group_key !== right.group_key) return false;
  if (left.year_start === null || right.year_start === null) return true;
  return left.year_start <= right.year_end && right.year_start <= left.year_end;
}

function selectedCards() {
  return Array.from(document.querySelectorAll('.card')).filter(card => selectedIndices.has(Number(card.dataset.index)));
}

function overlapPairs() {
  const cards = selectedCards();
  const pairs = [];
  for (let i = 0; i < cards.length; i++) {
    const left = metadataFor(cards[i]);
    if (left.issue_start === null) continue;
    for (let j = i + 1; j < cards.length; j++) {
      const right = metadataFor(cards[j]);
      if (right.issue_start !== null && sameRun(left, right) &&
          left.issue_start <= right.issue_end && right.issue_start <= left.issue_end) {
        pairs.push([cards[i], cards[j]]);
      }
    }
  }
  return pairs;
}

function updateOverlapReport() {
  const report = document.getElementById('overlap-report');
  const pairs = overlapPairs();
  const unknown = selectedCards().filter(card => metadataFor(card).issue_start === null).length;
  report.textContent = (pairs.length ? `${pairs.length} possible overlaps in the selected issue ranges. ` : '') +
    (unknown ? `${unknown} selections have no explicit issue range; their overlap cannot be checked.` : '') +
    (pairs.length ? '\n' + pairs.slice(0, 8).map(pair => pair.map(card =>
      card.querySelector('.card-title').textContent).join(' / ')).join('\n') : '');
}

function preferSelection(type) {
  const cards = selectedCards();
  const favored = cards.filter(card => card.dataset.type === type);
  let removed = 0;
  cards.filter(card => card.dataset.type !== type).forEach(card => {
    const meta = metadataFor(card);
    if (!Number.isInteger(meta.issue_start) || !Number.isInteger(meta.issue_end)) return;
    const intervals = favored.map(metadataFor).filter(other => Number.isInteger(other.issue_start) && Number.isInteger(other.issue_end) && sameRun(meta, other))
      .map(other => [other.issue_start, other.issue_end]).sort((a, b) => a[0] - b[0]);
    let coveredThrough = meta.issue_start - 1;
    for (const [start, end] of intervals) {
      if (start > coveredThrough + 1) break;
      coveredThrough = Math.max(coveredThrough, end);
    }
    if (coveredThrough >= meta.issue_end) {
      selectedIndices.delete(Number(card.dataset.index));
      card.classList.remove('selected');
      removed++;
    }
  });
  updateHeader();
  document.getElementById('run-report').textContent = `Removed ${removed} fully covered selections. Partial overlaps and unknown contents were kept.`;
}

function selectMissing() {
  // Replace the selection so already-selected owned/hidden items aren't downloaded.
  clearSelection();
  const owned = [...ownedMetadata, ...allCards.map(metadataFor).filter(meta => meta.owned)];
  selectGroup(visibleCards().filter(card => {
    const meta = metadataFor(card);
    if (meta.owned) return false;
    if (!Number.isInteger(meta.issue_start) || !Number.isInteger(meta.issue_end)) return true;
    const intervals = owned.filter(other => Number.isInteger(other.issue_start) &&
      Number.isInteger(other.issue_end) && sameRun(meta, other))
      .map(other => [other.issue_start, other.issue_end]).sort((a, b) => a[0] - b[0]);
    let coveredThrough = meta.issue_start - 1;
    for (const [start, end] of intervals) {
      if (start > coveredThrough + 1) break;
      coveredThrough = Math.max(coveredThrough, end);
    }
    return coveredThrough < meta.issue_end;
  }));
}

function compressIssues(numbers) {
  if (!numbers.length) return 'none';
  const spans = [];
  let start = numbers[0];
  let end = start;
  for (const number of numbers.slice(1)) {
    if (number === end + 1) end = number;
    else { spans.push(start === end ? `#${start}` : `#${start}–${end}`); start = end = number; }
  }
  spans.push(start === end ? `#${start}` : `#${start}–${end}`);
  return spans.join(', ');
}

function checkRun() {
  const report = document.getElementById('run-report');
  const first = numericFilter('issue-from');
  const last = numericFilter('issue-to');
  if (!document.getElementById('series-filter').value || first === null || last === null ||
      !Number.isInteger(first) || !Number.isInteger(last) || first < 0 || last < first || last - first > 5000) {
    report.textContent = 'Choose one series and an integer issue range of up to 5,001 issues.';
    return;
  }
  const cards = allCards.filter(card => cardMatchesFilters(card, true));
  const savedOwned = [...ownedMetadata, ...allCards.map(metadataFor).filter(meta => meta.owned)].filter(meta => {
    if (meta.group_key !== document.getElementById('series-filter').value) return false;
    const from = numericFilter('year-from');
    const to = numericFilter('year-to');
    if (from === null && to === null) return true;
    if (meta.year_start === null) return document.getElementById('include-undated').checked;
    return meta.year_end >= (from ?? -Infinity) && meta.year_start <= (to ?? Infinity);
  });
  const owned = [], available = [], missing = [];
  for (let issue = first; issue <= last; issue++) {
    const covering = cards.filter(card => {
      const meta = metadataFor(card);
      return meta.issue_start !== null && meta.issue_start <= issue && meta.issue_end >= issue;
    });
    if (savedOwned.some(meta => meta.issue_start !== null && meta.issue_start <= issue && meta.issue_end >= issue)) owned.push(issue);
    else if (covering.length) available.push(issue);
    else missing.push(issue);
  }
  report.textContent = `Owned (${owned.length}): ${compressIssues(owned)}\n` +
    `Available, not owned (${available.length}): ${compressIssues(available)}\n` +
    `Not found in the matching listings (${missing.length}): ${compressIssues(missing)}\n` +
    'Coverage is inferred from titles and current filters, not verified against a complete series catalog.';
}
