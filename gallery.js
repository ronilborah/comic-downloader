// Organize the existing cards without changing their download or cover indices.
const allCards = Array.from(document.querySelectorAll('.card'));
const collator = new Intl.Collator(undefined, {numeric: true, sensitivity: 'base'});

function metadataFor(card) {
  return comicMetadata[card.dataset.index];
}

function numericFilter(id) {
  const value = document.getElementById(id).value.trim();
  return value !== '' && Number.isFinite(Number(value)) ? Number(value) : null;
}

function numberFor(meta) {
  return meta.issue_start ?? meta.book_number ?? Infinity;
}

function compareCards(a, b) {
  const left = metadataFor(a);
  const right = metadataFor(b);
  const mode = document.getElementById('sort-by').value;
  let compared = 0;
  if (mode === 'newest') {
    // Undated listings stay last in either year sort direction.
    compared = (right.year_start ?? -Infinity) - (left.year_start ?? -Infinity);
  } else if (mode === 'reading') {
    compared = (left.year_start ?? Infinity) - (right.year_start ?? Infinity);
  }
  if (compared && !Number.isNaN(compared)) return compared;
  if (mode !== 'title') {
    compared = numberFor(left) - numberFor(right);
    if (compared && !Number.isNaN(compared)) return compared;
  }
  return collator.compare(a.querySelector('.card-title').textContent,
                          b.querySelector('.card-title').textContent) ||
         Number(a.dataset.index) - Number(b.dataset.index);
}

function selectGroup(cards) {
  cards.forEach(card => {
    selectedIndices.add(Number(card.dataset.index));
    card.classList.add('selected');
  });
  updateHeader();
}

function renderGroups(cards) {
  const mode = document.getElementById('group-by').value;
  const groups = new Map();
  cards.forEach(card => {
    const meta = metadataFor(card);
    const key = mode === 'series' ? meta.group_key : mode === 'year' ? meta.years : 'all';
    if (!groups.has(key)) {
      groups.set(key, {label: mode === 'series' ? meta.group : mode === 'year' ? meta.years : 'Matching comics', cards: []});
    }
    groups.get(key).cards.push(card);
  });
  const entries = Array.from(groups.values());
  entries.sort((a, b) => {
    if (mode === 'year') {
      const left = metadataFor(a.cards[0]).year_start;
      const right = metadataFor(b.cards[0]).year_start;
      const direction = document.getElementById('sort-by').value === 'newest' ? -1 : 1;
      if (left === null && right !== null) return 1;
      if (right === null && left !== null) return -1;
      if (left !== right) return direction * (left - right);
    }
    return collator.compare(a.label, b.label);
  });

  const fragment = document.createDocumentFragment();
  entries.forEach(group => {
    const section = document.createElement('section');
    section.className = 'series-section';
    const heading = document.createElement('div');
    heading.className = 'series-heading';
    const summary = document.createElement('div');
    const title = document.createElement('h2');
    title.textContent = group.label;
    const detail = document.createElement('p');
    const singles = group.cards.filter(card => card.dataset.type === 'single').length;
    const years = Array.from(new Set(group.cards.map(card => metadataFor(card).years)));
    detail.textContent = `${group.cards.length} listings: ${singles} issues, ${group.cards.length - singles} collections` +
      (mode === 'series' ? ` / ${years.sort(collator.compare).join(', ')}` : '');
    summary.append(title, detail);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn';
    button.textContent = 'Select group';
    button.onclick = () => selectGroup(group.cards);
    heading.append(summary, button);
    const grid = document.createElement('div');
    grid.className = 'grid';
    group.cards.sort(compareCards).forEach(card => grid.append(card));
    section.append(heading, grid);
    fragment.append(section);
  });
  // Keep hidden cards in the DOM so existing selections remain reviewable.
  const hiddenCards = document.createElement('div');
  hiddenCards.hidden = true;
  allCards.filter(card => card.classList.contains('hidden')).forEach(card => hiddenCards.append(card));
  fragment.append(hiddenCards);
  document.getElementById('results').replaceChildren(fragment);
}

function applyFilters() {
  const series = document.getElementById('series-filter').value;
  const terms = document.getElementById('title-filter').value.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  const yearFrom = numericFilter('year-from');
  const yearTo = numericFilter('year-to');
  const issueFrom = numericFilter('issue-from');
  const issueTo = numericFilter('issue-to');
  const hasYears = yearFrom !== null || yearTo !== null;
  const hasIssues = issueFrom !== null || issueTo !== null;
  const invalidRange = (yearFrom !== null && yearTo !== null && yearFrom > yearTo) ||
                       (issueFrom !== null && issueTo !== null && issueFrom > issueTo);
  allCards.forEach(card => {
    const meta = metadataFor(card);
    const title = card.querySelector('.card-title').textContent.toLocaleLowerCase();
    const yearMatches = !hasYears || (meta.year_start === null ?
      document.getElementById('include-undated').checked :
      (meta.year_end >= (yearFrom ?? -Infinity) && meta.year_start <= (yearTo ?? Infinity)));
    const issueMatches = !hasIssues || (meta.issue_start !== null &&
      meta.issue_end >= (issueFrom ?? -Infinity) && meta.issue_start <= (issueTo ?? Infinity));
    const matches = !invalidRange && (activeFilter === 'all' || card.dataset.type === activeFilter) &&
      (!series || series === meta.group_key) && terms.every(term => title.includes(term)) && yearMatches && issueMatches;
    card.classList.toggle('hidden', !matches);
  });
  const cards = visibleCards();
  renderGroups(cards);
  document.getElementById('results-summary').textContent = invalidRange ?
    'The start of a range must be no greater than its end.' : `${cards.length} of ${totalResults} listings shown`;
  document.getElementById('empty-results').hidden = cards.length !== 0;
  updateHeader();
}

function resetFilters() {
  ['series-filter', 'title-filter', 'year-from', 'year-to', 'issue-from', 'issue-to'].forEach(id => {
    document.getElementById(id).value = '';
  });
  document.getElementById('include-undated').checked = false;
  document.getElementById('group-by').value = 'series';
  document.getElementById('sort-by').value = 'reading';
  setFilter('all');
}

const seriesOptions = new Map();
allCards.forEach(card => {
  const meta = metadataFor(card);
  if (!seriesOptions.has(meta.group_key)) seriesOptions.set(meta.group_key, {label: meta.group, count: 0});
  seriesOptions.get(meta.group_key).count++;
});
Array.from(seriesOptions.entries()).sort((a, b) => collator.compare(a[1].label, b[1].label)).forEach(([key, value]) => {
  const option = document.createElement('option');
  option.value = key;
  option.textContent = `${value.label} (${value.count})`;
  document.getElementById('series-filter').append(option);
});
setFilter(activeFilter);
