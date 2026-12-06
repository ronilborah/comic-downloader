// Run the generated gallery script against a small in-memory DOM.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));

class Element {
  constructor(tag = 'div') {
    this.tag = tag;
    this.children = [];
    this.classes = new Set();
    this.dataset = {};
    this.value = '';
    this.textContent = '';
    this.style = {};
    this.hidden = false;
    this.checked = false;
    this.classList = {
      contains: name => this.classes.has(name),
      add: name => this.classes.add(name),
      remove: name => this.classes.delete(name),
      toggle: (name, on) => { if (on) this.classes.add(name); else this.classes.delete(name); },
    };
  }
  set className(value) { this.classes = new Set(value.split(/\s+/)); }
  get className() { return Array.from(this.classes).join(' '); }
  set innerText(value) { this.textContent = value; }
  get innerText() { return this.textContent; }
  set innerHTML(value) { this.children = []; }
  append(...nodes) {
    nodes.forEach(node => {
      if (node.tag === 'fragment') { this.append(...Array.from(node.children)); return; }
      if (node.parentElement) {
        const old = node.parentElement.children;
        old.splice(old.indexOf(node), 1);
      }
      node.parentElement = this;
      this.children.push(node);
    });
  }
  appendChild(node) { this.append(node); }
  replaceChildren(...nodes) {
    this.children.forEach(child => { child.parentElement = null; });
    this.children = [];
    this.append(...nodes);
  }
  querySelector(selector) {
    return descendants(this).find(node => node.classes.has(selector.slice(1))) ?? null;
  }
}

function descendants(element) {
  return element.children.flatMap(child => [child, ...descendants(child)]);
}

const root = new Element();
const ids = new Map();
for (const id of ['results', 'series-filter', 'title-filter', 'year-from', 'year-to', 'issue-from',
                  'issue-to', 'group-by', 'sort-by', 'include-undated', 'results-summary', 'empty-results',
                  'select-count', 'download-btn', 'tab-all', 'tab-single', 'tab-collection',
                  'modal-backdrop', 'selected-list']) {
  const element = new Element();
  ids.set(id, element);
  root.append(element);
}
for (const id of ['exclude-filter', 'hide-owned', 'run-report', 'overlap-report', 'output-format',
                  'download-dest', 'preset-name', 'preset-status']) {
  const element = new Element();
  ids.set(id, element);
  root.append(element);
}
ids.get('group-by').value = 'series';
ids.get('sort-by').value = 'reading';
payload.cards.forEach(item => {
  const card = new Element();
  card.className = 'card';
  card.dataset = {index: item.index, type: item.type};
  const title = new Element('p');
  title.className = 'card-title';
  title.textContent = item.title;
  card.append(title);
  ids.get('results').append(card);
});

const document = {
  getElementById: id => ids.get(id),
  createElement: tag => new Element(tag),
  createDocumentFragment: () => new Element('fragment'),
  querySelectorAll: selector => {
    const cards = descendants(root).filter(element => element.classes.has('card'));
    if (selector === '.card img') return [];
    if (selector === '.card') return cards;
    if (selector === '.card:not(.hidden)') return cards.filter(card => !card.classes.has('hidden'));
    if (selector === '.card.hidden.selected') return cards.filter(card => card.classes.has('hidden') && card.classes.has('selected'));
    throw new Error(`Unsupported selector ${selector}`);
  },
  querySelector: selector => {
    const match = selector.match(/\.card\[data-index="(\d+)"\]/);
    return document.querySelectorAll('.card').find(card => card.dataset.index === match?.[1]);
  },
};
const context = vm.createContext({document, console, Intl, Date, Set, Map, Number, Array});
const script = payload.html.match(/<script>([\s\S]*?)<\/script>/)[1];
vm.runInContext(script, context);
function run(code) { return vm.runInContext(code, context); }
function visibleIds() { return document.querySelectorAll('.card:not(.hidden)').map(card => Number(card.dataset.index)); }
function set(id, value) { ids.get(id).value = value; }

// Numeric sort, year order, grouping, and stable underlying indices.
assert.deepEqual(visibleIds(), [1, 6, 3, 2, 4, 5, 7]);
assert.equal(document.querySelectorAll('.card').length, 7);
assert.equal(ids.get('series-filter').children.length, 2);

set('series-filter', 'batman|');
set('year-from', '2016');
set('year-to', '2016');
set('issue-from', '2');
set('issue-to', '2');
run('applyFilters()');
assert.deepEqual(visibleIds(), [6, 3]); // A bundle overlaps issue #2.
run("setFilter('single'); selectAll()");
assert.deepEqual(visibleIds(), [3]);
assert.equal(run('selectedIndices.has(3)'), true);
assert.equal(run('selectedIndices.size'), 1);

// Changing filters preserves selections, and confirms their original indices.
set('year-from', '2024');
set('year-to', '2024');
set('issue-from', '');
set('issue-to', '');
run('applyFilters()');
assert.deepEqual(visibleIds(), [4]);
assert.match(ids.get('select-count').textContent, /1 hidden/);
run('openConfirmation()');
assert.equal(ids.get('selected-list').children[0].textContent, '#3 - Batman #2 (2016)');

// Unknown years are excluded only when a year filter is present.
ids.get('include-undated').checked = true;
run('applyFilters()');
assert.deepEqual(visibleIds(), [4, 5]);
set('year-from', '2025');
set('year-to', '2024');
run('applyFilters()');
assert.deepEqual(visibleIds(), []);
assert.match(ids.get('results-summary').textContent, /start of a range/);

run('resetFilters(); clearSelection()');
assert.equal(visibleIds().length, 7);
assert.equal(run('selectedIndices.size'), 0);
set('title-filter', 'batman #10');
run('applyFilters()');
assert.deepEqual(visibleIds(), [2]);

// Select group never picks hidden or unrelated cards.
set('title-filter', '');
set('series-filter', 'batman|');
set('group-by', 'year');
run('applyFilters()');
const sections = ids.get('results').children.filter(child => child.className === 'series-section');
const year2016 = sections.find(section => section.children[0].children[0].children[0].textContent === '2016');
year2016.children[0].children[1].onclick();
assert.equal(run('selectedIndices.size'), 3);
assert.equal(run('selectedIndices.has(7)'), false);
set('group-by', 'none');
set('sort-by', 'issue');
run('applyFilters()');
assert.deepEqual(visibleIds(), [1, 4, 6, 3, 5, 2]);

// Completeness accounts for explicit bundles and owned files, even when hidden.
run('resetFilters(); clearSelection(); comicMetadata["1"].owned = true');
set('series-filter', 'batman|');
set('year-from', '2016');
set('year-to', '2016');
set('issue-from', '1');
set('issue-to', '10');
ids.get('hide-owned').checked = true;
run('applyFilters(); checkRun()');
assert.match(ids.get('run-report').textContent, /Owned \(1\): #1/);
assert.match(ids.get('run-report').textContent, /Available, not owned \(6\): #2–6, #10/);
assert.match(ids.get('run-report').textContent, /Not found in the matching listings \(3\): #7–9/);
run('ownedMetadata.push({...comicMetadata["1"], issue_start: 7, issue_end: 7}); checkRun()');
assert.match(ids.get('run-report').textContent, /Owned \(2\): #1, #7/);
assert.match(ids.get('run-report').textContent, /Not found in the matching listings \(2\): #8–9/);
run('ownedMetadata.pop()');
run('selectMissing()');
assert.equal(run('selectedIndices.has(1)'), false);
assert.equal(run('selectedIndices.has(4)'), false);
assert.equal(run('selectedIndices.has(6)'), true);
assert.match(ids.get('overlap-report').textContent, /overlaps/);
run("preferSelection('collection')");
assert.equal(run('selectedIndices.has(3)'), false);
assert.equal(run('selectedIndices.has(2)'), true); // #10 isn't covered by the bundle.

// A partial set of singles must never remove a larger bundle.
run('clearSelection(); selectGroup(allCards.filter(card => [1,3,6].includes(Number(card.dataset.index))))');
run("preferSelection('single')");
assert.equal(run('selectedIndices.has(6)'), true);
run('comicMetadata["6"].owned = true; selectMissing()');
assert.equal(run('selectedIndices.has(3)'), false); // Already covered by the owned #1–6 bundle.
assert.equal(run('selectedIndices.has(2)'), true);
run('comicMetadata["6"].owned = false');
set('exclude-filter', '#10');
run('applyFilters()');
assert.equal(visibleIds().includes(2), false);

// Presets restore controls and preserve a saved series absent from new results.
run('initialPreset.filters = {"series-filter":"absent|","issue-from":"1","issue-to":"5"}; initialPreset.format="native"; initialPreset.dest="~/Comics"; applyInitialPreset(); applyFilters()');
assert.deepEqual(visibleIds(), []);
assert.equal(ids.get('output-format').value, 'native');
assert.equal(ids.get('download-dest').value, '~/Comics');
assert.equal(ids.get('series-filter').children.at(-1).value, 'absent|');
console.log('Gallery interaction checks passed.');

let savedBody;
context.fetch = async (url, options) => {
  assert.equal(url, '/presets');
  savedBody = JSON.parse(options.body);
  return {ok: true, json: async () => ({status: 'success'})};
};
set('preset-name', 'Saved run');
Promise.resolve(run('saveRunPreset()')).then(() => {
  assert.equal(savedBody.name, 'Saved run');
  assert.equal(savedBody.format, 'native');
  assert.equal(savedBody.dest, '~/Comics');
  assert.equal(savedBody.filters['series-filter'], 'absent|');
  assert.match(ids.get('preset-status').textContent, /Saved/);
}).catch(error => { console.error(error); process.exitCode = 1; });
