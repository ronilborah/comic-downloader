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
    const key = mode === 'search' ? meta.query : mode === 'series' ? meta.group_key : mode === 'year' ? meta.years : 'all';
    if (!groups.has(key)) {
      groups.set(key, {label: mode === 'search' ? meta.query : mode === 'series' ? meta.group : mode === 'year' ? meta.years : 'Matching comics', cards: []});
    }
    groups.get(key).cards.push(card);
  });
  const entries = Array.from(groups.values());
  entries.sort((a, b) => {
    if (mode === 'search') return searchQueries.indexOf(a.label) - searchQueries.indexOf(b.label);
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

function cardMatchesFilters(card, ignoreOwned = false) {
  const series = document.getElementById('series-filter').value;
  const terms = document.getElementById('title-filter').value.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  const excluded = document.getElementById('exclude-filter').value.toLocaleLowerCase().split(',').map(term => term.trim()).filter(Boolean);
  const yearFrom = numericFilter('year-from');
  const yearTo = numericFilter('year-to');
  const issueFrom = numericFilter('issue-from');
  const issueTo = numericFilter('issue-to');
  const hasYears = yearFrom !== null || yearTo !== null;
  const hasIssues = issueFrom !== null || issueTo !== null;
  const invalidRange = (yearFrom !== null && yearTo !== null && yearFrom > yearTo) ||
                       (issueFrom !== null && issueTo !== null && issueFrom > issueTo);
  const meta = metadataFor(card);
    const title = card.querySelector('.card-title').textContent.toLocaleLowerCase();
    const yearMatches = !hasYears || (meta.year_start === null ?
      document.getElementById('include-undated').checked :
      (meta.year_end >= (yearFrom ?? -Infinity) && meta.year_start <= (yearTo ?? Infinity)));
    const issueMatches = !hasIssues || (meta.issue_start !== null &&
      meta.issue_end >= (issueFrom ?? -Infinity) && meta.issue_start <= (issueTo ?? Infinity));
  return !invalidRange && (activeFilter === 'all' || card.dataset.type === activeFilter) &&
      (!series || series === meta.group_key) && terms.every(term => title.includes(term)) &&
      !excluded.some(term => title.includes(term)) && yearMatches && issueMatches &&
      (ignoreOwned || !document.getElementById('hide-owned').checked || !meta.owned);
}

function applyFilters() {
  allCards.forEach(card => card.classList.toggle('hidden', !cardMatchesFilters(card)));
  const yearFrom = numericFilter('year-from');
  const yearTo = numericFilter('year-to');
  const issueFrom = numericFilter('issue-from');
  const issueTo = numericFilter('issue-to');
  const invalidRange = (yearFrom !== null && yearTo !== null && yearFrom > yearTo) ||
                       (issueFrom !== null && issueTo !== null && issueFrom > issueTo);
  const cards = visibleCards();
  renderGroups(cards);
  document.getElementById('results-summary').textContent = invalidRange ?
    'The start of a range must be no greater than its end.' : `${cards.length} of ${totalResults} listings shown`;
  document.getElementById('empty-results').hidden = cards.length !== 0;
  updateHeader();
  document.getElementById('run-report').textContent = '';
}

function resetFilters() {
  ['series-filter', 'title-filter', 'exclude-filter', 'year-from', 'year-to', 'issue-from', 'issue-to'].forEach(id => {
    document.getElementById(id).value = '';
  });
  document.getElementById('include-undated').checked = false;
  document.getElementById('hide-owned').checked = false;
  document.getElementById('group-by').value = searchQueries.length > 1 ? 'search' : 'series';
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
applyInitialPreset();
setFilter(activeFilter);

// Fetch details for covers as they approach the viewport. Cards retain their
// controls and values when sorting or filtering moves them between groups.
function loadListing(card) {
  if (!card.listingRequest) {
    card.listingRequest = renderListing(card).finally(() => { delete card.listingRequest; });
  }
  return card.listingRequest;
}

async function renderListing(card) {
  const panel = card.querySelector('.listing-info');
  if (!panel || panel.dataset.ready) return;
  const status = panel.querySelector('.detail-status');
  const retry = panel.querySelector('.detail-retry');
  const select = panel.querySelector('.source-choice');
  const index = Number(card.dataset.index);
  status.textContent = 'Loading listing details…';
  retry.hidden = true;
  try {
    const response = await fetch('/details/' + index);
    if (!response.ok) throw new Error('Listing details unavailable.');
    const listing = await response.json();
    if (listing.book_format) card.querySelector('.type-badge').textContent = listing.book_format;
    const collects = panel.querySelector('.collected');
    if (listing.collects.length) {
      collects.textContent = 'Collects ' + listing.collects.join('; ');
      collects.hidden = false;
    } else if (card.dataset.type === 'collection') {
      collects.textContent = 'Collected issues unspecified.';
      collects.hidden = false;
    }
    const synopsis = panel.querySelector('.synopsis');
    const description = listing.description;
    if (description.length > 160) {
      const details = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = description.slice(0, 150).replace(/\s+\S*$/, '') + '…';
      const body = document.createElement('p');
      body.textContent = description;
      details.append(summary, body);
      details.ontoggle = () => { summary.textContent = details.open ? 'Description' :
        description.slice(0, 150).replace(/\s+\S*$/, '') + '…'; };
      synopsis.replaceChildren(details);
    } else {
      synopsis.textContent = description;
    }
    const editions = Object.keys(listing.editions);
    const groups = new Map();
    for (const source of listing.options) {
      let parent = select;
      if (source.edition && editions.length > 1) {
        if (!groups.has(source.edition)) {
          const group = document.createElement('optgroup');
          group.label = source.edition;
          select.append(group);
          groups.set(source.edition, group);
        }
        parent = groups.get(source.edition);
      }
      const option = document.createElement('option');
      option.value = source.id;
      option.textContent = source.label + (source.kind === 'browser' ? ' (opens host)' : '');
      parent.append(option);
    }
    function updateEdition() {
      const source = listing.options.find(option => option.id === select.value);
      const edition = source?.edition || (editions.length === 1 ? editions[0] : '');
      const fields = listing.editions[edition] || {};
      panel.querySelector('.edition-info').textContent = edition
        ? Object.entries(fields).map(([key, value]) => key + ': ' + value).join(' · ')
        : editions.map(name => [name, listing.editions[name].Size].filter(Boolean).join(' · ')).join(' / ');
      if (select.value) chosenSources.set(index, select.value);
      else chosenSources.delete(index);
    }
    select.onchange = updateEdition;
    updateEdition();
    status.textContent = description || listing.collects.length ? '' : 'No description on this listing.';
    panel.dataset.ready = 'true';
  } catch (error) {
    status.textContent = 'Listing details unavailable. Default download is available.';
    retry.hidden = false;
    retry.onclick = () => loadListing(card);
  }
}

if (typeof IntersectionObserver !== 'undefined') {
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      observer.unobserve(entry.target);
      loadListing(entry.target);
    }
  }, {rootMargin: '200px'});
  allCards.forEach(card => observer.observe(card));
}

function reviewSource(card, row) {
  const original = card.querySelector('.source-choice');
  if (!original) return;
  const select = document.createElement('select');
  select.className = 'source-choice';
  select.setAttribute('aria-label', original.getAttribute('aria-label'));
  function sync() {
    select.replaceChildren(...Array.from(original.children, child => child.cloneNode(true)));
    select.value = original.value;
  }
  sync();
  select.onchange = () => {
    original.value = select.value;
    original.dispatchEvent(new Event('change'));
  };
  row.append(select);
  const refresh = () => loadListing(card).then(sync);
  select.onfocus = () => {
    if (!card.querySelector('.listing-info').dataset.ready) refresh();
  };
  if (reviewObserver) reviewObserver.observe(row);
  row.refreshSources = refresh;
}

const reviewObserver = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (entry.isIntersecting) {
      reviewObserver.unobserve(entry.target);
      entry.target.refreshSources();
    }
  }
});
