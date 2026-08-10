function normalizedAddressQuery(value) {
  return String(value || '').trim().replace(/\s+/g, ' ');
}

function selectedAddressForValue(selected, value) {
  if (!selected) return null;
  return normalizedAddressQuery(value) === normalizedAddressQuery(selected.address) ? selected : null;
}

function nextAddressOptionIndex(currentIndex, suggestionCount, key) {
  if (suggestionCount <= 0) return -1;
  const direction = key === 'ArrowUp' ? -1 : 1;
  if (currentIndex < 0) return direction > 0 ? 0 : suggestionCount - 1;
  return Math.max(0, Math.min(currentIndex + direction, suggestionCount - 1));
}

function addressSearchRequest(query, providerFallback) {
  return { query, limit: 5, provider_fallback: Boolean(providerFallback) };
}

function addressProviderControlState(configured) {
  return { checked: Boolean(configured), disabled: !configured };
}

function generatedStopName(currentValue, wasGenerated, suggestionLabel) {
  const current = String(currentValue || '');
  const label = String(suggestionLabel || '').trim();
  if (label && (!current.trim() || wasGenerated)) return { value: label, generated: true };
  return { value: current, generated: false };
}

function clearedGeneratedStopName(currentValue, wasGenerated) {
  return { value: wasGenerated ? '' : String(currentValue || ''), generated: false };
}

function serializeStopAddressPayload(stops) {
  return stops.map(stop => ({
    name: stop.name,
    address: stop.address,
    lat: stop.coordinate ? Number(stop.coordinate.lat) : null,
    lon: stop.coordinate ? Number(stop.coordinate.lon) : null,
    coordinate_source: stop.coordinate?.source || null,
    coordinate_verified: stop.coordinate ? Boolean(stop.coordinate.verified) : null,
  }));
}

const addressSearchTestApi = {
  addressProviderControlState,
  addressSearchRequest,
  clearedGeneratedStopName,
  generatedStopName,
  nextAddressOptionIndex,
  normalizedAddressQuery,
  selectedAddressForValue,
  serializeStopAddressPayload,
};

if (typeof module !== 'undefined' && module.exports) module.exports = addressSearchTestApi;

if (typeof document !== 'undefined') {
const form = document.querySelector('#ride-form');
const stopList = document.querySelector('#stop-list');
const stopTemplate = document.querySelector('#stop-template');
const presetInput = document.querySelector('#preset-id');

let configuration = null;
let distanceBoundsTouched = false;
let confirmedLocations = [];
let locationsConfirmed = false;
let activeJobId = null;
let currentResult = null;
let selectedCandidateId = null;
let showingComparisonMap = false;
let toastTimer = null;

const ADDRESS_SEARCH_MIN_CHARS = 4;
const ADDRESS_SEARCH_DEBOUNCE_MS = 575;
const addressSearchStates = new WeakMap();
const addressSearchInputs = new Set();
let addressSearchSequence = 0;

function formatAddressSource(value) {
  const source = String(value || 'address provider').replace(/[_-]+/g, ' ').trim();
  return source ? source.charAt(0).toUpperCase() + source.slice(1) : 'Address provider';
}

function setAddressSearchStatus(state, message = '', tone = '') {
  state.status.textContent = message;
  state.status.dataset.tone = tone;
  state.status.hidden = !message;
}

function closeAddressSearch(input) {
  const state = addressSearchStates.get(input);
  if (!state) return;
  state.list.hidden = true;
  state.activeIndex = -1;
  input.setAttribute('aria-expanded', 'false');
  input.removeAttribute('aria-activedescendant');
}

function cancelAddressSearch(input) {
  const state = addressSearchStates.get(input);
  if (!state) return;
  window.clearTimeout(state.timer);
  state.timer = null;
  if (state.controller) state.controller.abort();
  state.controller = null;
  input.removeAttribute('aria-busy');
}

function clearAddressSelection(input, resetQuery = false) {
  const state = addressSearchStates.get(input);
  if (!state) return;
  state.selected = null;
  input.classList.remove('address-selected');
  delete input.dataset.coordinateSource;
  delete input.dataset.coordinateVerified;
  if (resetQuery) {
    state.lastQuery = '';
    state.suggestions = [];
    cancelAddressSearch(input);
    closeAddressSearch(input);
  }
  setAddressSearchStatus(state);
}

function clearGeneratedStopNameForAddress(input) {
  const stopName = input.closest('.stop-row')?.querySelector('.stop-name');
  if (!stopName) return;
  const result = clearedGeneratedStopName(stopName.value, stopName.dataset.addressGenerated === 'true');
  stopName.value = result.value;
  delete stopName.dataset.addressGenerated;
}

function discardAddressAutocomplete(input) {
  cancelAddressSearch(input);
  addressSearchInputs.delete(input);
  addressSearchStates.delete(input);
}

function closeAllAddressSearches(except = null) {
  addressSearchInputs.forEach(input => {
    if (input !== except) closeAddressSearch(input);
  });
}

function providerAddressFallbackEnabled() {
  const control = document.querySelector('#address-provider-fallback');
  return Boolean(control?.checked && !control.disabled);
}

function updateAddressProviderDisclosure() {
  const control = document.querySelector('#address-provider-fallback');
  const note = document.querySelector('#address-provider-note');
  if (!control || !note) return;
  if (control.disabled) {
    note.textContent = 'GraphHopper autocomplete is unavailable. Saved local address matches still appear.';
  } else if (control.checked) {
    note.textContent = 'Saved local addresses are checked first. If needed, partial address text is sent to GraphHopper after you pause typing.';
  } else {
    note.textContent = 'Local-only autocomplete is on. No partial address text is sent while you type.';
  }
}

function configureAddressProviderFallback(configured) {
  const control = document.querySelector('#address-provider-fallback');
  if (!control) return;
  const state = addressProviderControlState(configured);
  control.checked = state.checked;
  control.disabled = state.disabled;
  updateAddressProviderDisclosure();
}

function resetAddressSearchResults() {
  addressSearchInputs.forEach(input => {
    const state = addressSearchStates.get(input);
    if (!state) return;
    cancelAddressSearch(input);
    closeAddressSearch(input);
    state.lastQuery = '';
    state.suggestions = [];
    if (!state.selected) setAddressSearchStatus(state);
  });
  const active = document.activeElement;
  if (active?.matches?.('.address-input')) queueAddressSearch(active);
}

function updateActiveAddressOption(input, nextIndex) {
  const state = addressSearchStates.get(input);
  if (!state || !state.suggestions.length) return;
  state.activeIndex = Math.max(0, Math.min(nextIndex, state.suggestions.length - 1));
  [...state.list.querySelectorAll('[role="option"]')].forEach((option, index) => {
    const active = index === state.activeIndex;
    option.classList.toggle('active', active);
    option.setAttribute('aria-selected', String(active));
    if (active) {
      input.setAttribute('aria-activedescendant', option.id);
      option.scrollIntoView({ block: 'nearest' });
    }
  });
}

function selectAddressSuggestion(input, suggestion) {
  const state = addressSearchStates.get(input);
  if (!state) return;
  const value = String(suggestion.address || suggestion.label || '').trim();
  if (!value) return;
  state.selected = {
    address: value,
    label: String(suggestion.label || value),
    lat: Number(suggestion.lat),
    lon: Number(suggestion.lon),
    source: String(suggestion.source || 'address search'),
    verified: Boolean(suggestion.verified),
  };
  input.value = value;
  input.classList.add('address-selected');
  input.dataset.coordinateSource = state.selected.source;
  input.dataset.coordinateVerified = String(state.selected.verified);
  const stopName = input.closest('.stop-row')?.querySelector('.stop-name');
  if (stopName) {
    const nextName = generatedStopName(
      stopName.value,
      stopName.dataset.addressGenerated === 'true',
      state.selected.label,
    );
    stopName.value = nextName.value;
    if (nextName.generated) stopName.dataset.addressGenerated = 'true';
    else delete stopName.dataset.addressGenerated;
  }
  state.lastQuery = normalizedAddressQuery(value);
  closeAddressSearch(input);
  setAddressSearchStatus(
    state,
    state.selected.verified
      ? `✓ Verified match · ${formatAddressSource(state.selected.source)}`
      : `Location suggestion · ${formatAddressSource(state.selected.source)} · review the pin`,
    state.selected.verified ? 'verified' : 'notice',
  );
  invalidateLocations();
  input.focus();
}

function renderAddressSuggestions(input, suggestions) {
  const state = addressSearchStates.get(input);
  if (!state) return;
  state.list.replaceChildren();
  state.activeIndex = -1;
  state.suggestions = suggestions;
  input.removeAttribute('aria-activedescendant');
  if (!suggestions.length) {
    closeAddressSearch(input);
    setAddressSearchStatus(state, 'No matching addresses yet. Keep typing or enter the full address.', 'notice');
    return;
  }
  suggestions.forEach((suggestion, index) => {
    const option = document.createElement('span');
    option.id = `${state.list.id}-option-${index}`;
    option.className = 'address-suggestion';
    option.setAttribute('role', 'option');
    option.setAttribute('aria-selected', 'false');

    const copy = document.createElement('span');
    copy.className = 'address-suggestion-copy';
    const label = document.createElement('strong');
    label.textContent = suggestion.label || suggestion.address;
    copy.append(label);
    if (suggestion.address && suggestion.address !== suggestion.label) {
      const address = document.createElement('span');
      address.textContent = suggestion.address;
      copy.append(address);
    }

    const provenance = document.createElement('small');
    provenance.className = suggestion.verified ? 'verified-suggestion' : '';
    provenance.textContent = suggestion.verified
      ? `✓ Verified · ${formatAddressSource(suggestion.source)}`
      : formatAddressSource(suggestion.source);
    option.append(copy, provenance);
    option.addEventListener('pointerdown', event => event.preventDefault());
    option.addEventListener('click', () => selectAddressSuggestion(input, suggestion));
    option.addEventListener('pointermove', () => updateActiveAddressOption(input, index));
    state.list.append(option);
  });
  setAddressSearchStatus(state);
  state.list.hidden = false;
  input.setAttribute('aria-expanded', 'true');
}

async function performAddressSearch(input, query) {
  const state = addressSearchStates.get(input);
  if (!state || document.activeElement !== input || normalizedAddressQuery(input.value) !== query) return;
  if (state.controller) state.controller.abort();
  const controller = new AbortController();
  state.controller = controller;
  state.lastQuery = query;
  input.setAttribute('aria-busy', 'true');
  closeAddressSearch(input);
  setAddressSearchStatus(state, 'Finding address matches…', 'loading');
  try {
    const response = await readJson(await fetch('/api/address-search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(addressSearchRequest(query, providerAddressFallbackEnabled())),
      signal: controller.signal,
    }));
    if (state.controller !== controller || document.activeElement !== input || normalizedAddressQuery(input.value) !== query) return;
    const suggestions = (Array.isArray(response.suggestions) ? response.suggestions : [])
      .filter(suggestion => suggestion && (suggestion.address || suggestion.label)
        && Number.isFinite(Number(suggestion.lat)) && Number.isFinite(Number(suggestion.lon)))
      .map(suggestion => ({
        ...suggestion,
        lat: Number(suggestion.lat),
        lon: Number(suggestion.lon),
      }));
    renderAddressSuggestions(input, suggestions);
  } catch (error) {
    if (error.name === 'AbortError' || state.controller !== controller) return;
    closeAddressSearch(input);
    setAddressSearchStatus(state, 'Fast address search is unavailable. You can still enter the full address.', 'notice');
  } finally {
    if (state.controller === controller) {
      state.controller = null;
      input.removeAttribute('aria-busy');
    }
  }
}

function queueAddressSearch(input) {
  const state = addressSearchStates.get(input);
  if (!state) return;
  window.clearTimeout(state.timer);
  state.timer = null;
  const query = normalizedAddressQuery(input.value);
  if (document.activeElement !== input) return;
  if (query.length < ADDRESS_SEARCH_MIN_CHARS) {
    cancelAddressSearch(input);
    closeAddressSearch(input);
    const remaining = ADDRESS_SEARCH_MIN_CHARS - query.length;
    setAddressSearchStatus(state, query ? `Type ${remaining} more character${remaining === 1 ? '' : 's'} to search.` : '');
    return;
  }
  if (query === state.lastQuery) {
    if (state.suggestions.length && !state.selected) renderAddressSuggestions(input, state.suggestions);
    return;
  }
  if (state.controller) state.controller.abort();
  closeAddressSearch(input);
  setAddressSearchStatus(state, 'Waiting for you to finish typing…', 'loading');
  state.timer = window.setTimeout(() => performAddressSearch(input, query), ADDRESS_SEARCH_DEBOUNCE_MS);
}

function selectedAddressCoordinate(input) {
  const state = addressSearchStates.get(input);
  return selectedAddressForValue(state?.selected, input.value);
}

function setupAddressAutocomplete(input) {
  if (!input || addressSearchStates.has(input)) return;
  addressSearchSequence += 1;
  const wrapper = document.createElement('div');
  wrapper.className = 'address-search';
  const list = document.createElement('div');
  list.id = `address-suggestions-${addressSearchSequence}`;
  list.className = 'address-suggestions';
  list.setAttribute('role', 'listbox');
  list.setAttribute('aria-label', 'Address suggestions');
  list.hidden = true;
  const status = document.createElement('span');
  status.id = `address-search-status-${addressSearchSequence}`;
  status.className = 'address-search-status';
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  status.hidden = true;
  input.replaceWith(wrapper);
  wrapper.append(input, list, status);
  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-autocomplete', 'list');
  input.setAttribute('aria-expanded', 'false');
  input.setAttribute('aria-controls', list.id);
  input.setAttribute('aria-describedby', status.id);

  const state = {
    list,
    status,
    timer: null,
    controller: null,
    lastQuery: '',
    suggestions: [],
    activeIndex: -1,
    selected: null,
  };
  addressSearchStates.set(input, state);
  addressSearchInputs.add(input);

  input.addEventListener('input', () => {
    clearGeneratedStopNameForAddress(input);
    clearAddressSelection(input);
    invalidateLocations();
    queueAddressSearch(input);
  });
  input.addEventListener('focus', () => {
    closeAllAddressSearches(input);
    queueAddressSearch(input);
  });
  input.addEventListener('blur', () => {
    cancelAddressSearch(input);
    window.setTimeout(() => closeAddressSearch(input), 120);
  });
  input.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      cancelAddressSearch(input);
      closeAddressSearch(input);
      event.preventDefault();
      return;
    }
    if (!['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) return;
    if (event.key === 'Enter') {
      if (!state.list.hidden && state.activeIndex >= 0) {
        event.preventDefault();
        selectAddressSuggestion(input, state.suggestions[state.activeIndex]);
      }
      return;
    }
    if (state.list.hidden && state.suggestions.length && !state.selected) renderAddressSuggestions(input, state.suggestions);
    if (state.list.hidden || !state.suggestions.length) return;
    event.preventDefault();
    const nextIndex = nextAddressOptionIndex(state.activeIndex, state.suggestions.length, event.key);
    updateActiveAddressOption(input, nextIndex);
  });
}

function invalidateLocations(clearPresetId = true) {
  confirmedLocations = [];
  locationsConfirmed = false;
  document.querySelector('#location-confirmation').hidden = true;
  document.querySelector('#build-button-label').textContent = 'Review locations';
  if (clearPresetId) presetInput.value = '';
}

function addStop(stop = { name: '', address: '' }) {
  const row = stopTemplate.content.firstElementChild.cloneNode(true);
  row.querySelector('.stop-name').value = stop.name;
  const addressInput = row.querySelector('.stop-address');
  addressInput.value = stop.address;
  setupAddressAutocomplete(addressInput);
  row.querySelector('.remove-stop').addEventListener('click', () => {
    if (stopList.children.length <= 1) return;
    discardAddressAutocomplete(addressInput);
    row.remove();
    renumberStops();
    invalidateLocations();
  });
  row.querySelector('.move-up').addEventListener('click', () => {
    if (!row.previousElementSibling) return;
    stopList.insertBefore(row, row.previousElementSibling);
    renumberStops();
    invalidateLocations();
  });
  row.querySelector('.move-down').addEventListener('click', () => {
    if (!row.nextElementSibling) return;
    stopList.insertBefore(row.nextElementSibling, row);
    renumberStops();
    invalidateLocations();
  });
  row.querySelector('.stop-name').addEventListener('input', event => {
    delete event.currentTarget.dataset.addressGenerated;
    invalidateLocations();
  });
  stopList.append(row);
  renumberStops();
}

function renumberStops() {
  [...stopList.children].forEach((row, index) => {
    row.querySelector('.stop-number').textContent = index + 1;
    row.querySelector('.move-up').disabled = index === 0;
    row.querySelector('.move-down').disabled = index === stopList.children.length - 1;
    row.querySelector('.remove-stop').disabled = stopList.children.length === 1;
  });
}

function clearPreset() { presetInput.value = ''; }

function loadPreset() {
  const preset = configuration.preset;
  document.querySelector('#ride-name').value = preset.name;
  document.querySelector('#start-name').value = preset.startName;
  clearAddressSelection(document.querySelector('#start-address'), true);
  document.querySelector('#start-address').value = preset.startAddress;
  document.querySelector('#target-miles').value = preset.targetMiles;
  document.querySelector('#preferred-min-miles').value = preset.preferredMinimumMiles;
  document.querySelector('#preferred-max-miles').value = preset.preferredMaximumMiles;
  document.querySelector('#distance-priority').value = preset.distancePriority;
  document.querySelector('#route-shape').value = preset.loop ? 'loop' : 'open';
  document.querySelector('#optimize-order').checked = preset.optimizeOrder;
  stopList.querySelectorAll('.stop-address').forEach(discardAddressAutocomplete);
  stopList.replaceChildren();
  preset.stops.forEach(addStop);
  presetInput.value = preset.id;
  distanceBoundsTouched = false;
  invalidateLocations(false);
  updateTarget(false);
  updateDistancePriorityNote();
  form.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function updateTarget(syncBounds = true) {
  const target = Number(document.querySelector('#target-miles').value);
  document.querySelector('#target-output').textContent = `${target} miles`;
  if (syncBounds && !distanceBoundsTouched) {
    document.querySelector('#preferred-min-miles').value = Math.max(3, Math.round(target * 0.9));
    document.querySelector('#preferred-max-miles').value = Math.round(target * 1.1);
  }
}

function updateDistancePriorityNote() {
  const descriptions = {
    flexible: 'Flexible treats distance as advisory and keeps route quality first.',
    balanced: 'Balanced prefers a route inside the range while preserving route quality.',
    strict: 'Strict requires a route inside the range or reports that no compliant route was found.',
  };
  const priority = document.querySelector('#distance-priority').value;
  document.querySelector('#distance-priority-note').textContent = descriptions[priority];
}

function coordinateFor(kind, index = null) {
  return confirmedLocations.find(location => location.kind === kind && (kind === 'start' || Number(location.index) === index));
}

function requestPayload(includeCoordinates = true) {
  const startSearch = selectedAddressCoordinate(document.querySelector('#start-address'));
  const start = includeCoordinates ? coordinateFor('start') || startSearch : startSearch;
  return {
    name: document.querySelector('#ride-name').value,
    start_name: document.querySelector('#start-name').value,
    start_address: document.querySelector('#start-address').value,
    start_lat: start ? Number(start.lat) : null,
    start_lon: start ? Number(start.lon) : null,
    start_coordinate_source: start?.source || null,
    start_coordinate_verified: start ? Boolean(start.verified) : null,
    stops: serializeStopAddressPayload([...stopList.children].map((row, index) => {
      const searchCoordinate = selectedAddressCoordinate(row.querySelector('.stop-address'));
      const coordinate = includeCoordinates ? coordinateFor('stop', index) || searchCoordinate : searchCoordinate;
      return {
        name: row.querySelector('.stop-name').value,
        address: row.querySelector('.stop-address').value,
        coordinate,
      };
    })),
    target_miles: Number(document.querySelector('#target-miles').value),
    preferred_minimum_miles: Number(document.querySelector('#preferred-min-miles').value),
    preferred_maximum_miles: Number(document.querySelector('#preferred-max-miles').value),
    distance_priority: document.querySelector('#distance-priority').value,
    optimize_order: document.querySelector('#optimize-order').checked,
    loop: document.querySelector('#route-shape').value === 'loop',
    provider: 'graphhopper',
    preset: presetInput.value || null,
  };
}

async function readJson(response) {
  const text = await response.text();
  let payload = {};
  if (text) {
    try { payload = JSON.parse(text); } catch { throw new Error(`The local server returned an unreadable response (${response.status}).`); }
  }
  if (!response.ok) throw new Error(payload.error || payload.message || `Request failed (${response.status})`);
  return payload;
}

function setBuildBusy(busy, message = null) {
  const button = document.querySelector('#build-button');
  button.disabled = busy || !configuration?.providerConfigured;
  if (message) document.querySelector('#build-button-label').textContent = message;
}

function showToast(message, tone = 'success') {
  const toast = document.querySelector('#status-toast');
  window.clearTimeout(toastTimer);
  toast.textContent = message;
  toast.dataset.tone = tone;
  toast.hidden = false;
  toastTimer = window.setTimeout(() => { toast.hidden = true; }, 4500);
}

function createSvgElement(name, attributes = {}) {
  const element = document.createElementNS('http://www.w3.org/2000/svg', name);
  Object.entries(attributes).forEach(([key, value]) => element.setAttribute(key, value));
  return element;
}

function markLocationAdjusted(location, arrayIndex) {
  location.verified = false;
  location.source = 'user pin';
  const provenance = document.querySelector(`[data-location-provenance="${arrayIndex}"]`);
  if (provenance) {
    provenance.classList.remove('verified-location');
    provenance.textContent = 'Adjusted pin · review coordinates';
  }
  const link = document.querySelector(`[data-location-map-link="${arrayIndex}"]`);
  if (link) link.href = `https://www.openstreetmap.org/?mlat=${encodeURIComponent(location.lat)}&mlon=${encodeURIComponent(location.lon)}#map=18/${encodeURIComponent(location.lat)}/${encodeURIComponent(location.lon)}`;
}

function renderLocationMap() {
  const svg = document.querySelector('#location-map');
  svg.replaceChildren();
  const valid = confirmedLocations.filter(location => Number.isFinite(Number(location.lat)) && Number.isFinite(Number(location.lon)));
  const background = createSvgElement('rect', { x: 0, y: 0, width: 640, height: 420, rx: 18, class: 'map-background' });
  svg.append(background);
  for (let x = 40; x < 640; x += 80) svg.append(createSvgElement('line', { x1: x, y1: 0, x2: x, y2: 420, class: 'map-grid-line' }));
  for (let y = 40; y < 420; y += 80) svg.append(createSvgElement('line', { x1: 0, y1: y, x2: 640, y2: y, class: 'map-grid-line' }));
  if (!valid.length) return;

  const lats = valid.map(location => Number(location.lat));
  const lons = valid.map(location => Number(location.lon));
  const minLat = Math.min(...lats);
  const maxLat = Math.max(...lats);
  const minLon = Math.min(...lons);
  const maxLon = Math.max(...lons);
  const latSpan = Math.max(maxLat - minLat, 0.01);
  const lonSpan = Math.max(maxLon - minLon, 0.01);
  const point = location => ({
    x: 55 + ((Number(location.lon) - minLon) / lonSpan) * 530,
    y: 365 - ((Number(location.lat) - minLat) / latSpan) * 310,
  });
  const points = valid.map(location => point(location));
  let routeLine = null;
  if (points.length > 1) {
    routeLine = createSvgElement('polyline', {
      points: points.map(item => `${item.x},${item.y}`).join(' '),
      class: 'map-stop-line',
    });
    svg.append(routeLine);
  }
  valid.forEach((location, index) => {
    const arrayIndex = confirmedLocations.indexOf(location);
    const position = points[index];
    const group = createSvgElement('g', {
      class: `map-pin draggable ${location.kind === 'start' ? 'start' : ''}`,
      tabindex: 0,
      role: 'button',
      'aria-label': `${location.name} pin. Drag to adjust or use arrow keys.`,
    });
    const title = createSvgElement('title');
    title.textContent = `${location.name}: ${Number(location.lat).toFixed(5)}, ${Number(location.lon).toFixed(5)}`;
    const circle = createSvgElement('circle', { cx: position.x, cy: position.y, r: 18 });
    const text = createSvgElement('text', { x: position.x, y: position.y + 5, 'text-anchor': 'middle' });
    text.textContent = location.kind === 'start' ? 'S' : String(Number(location.index) + 1);
    group.append(title, circle, text);
    svg.append(group);

    const updateCoordinateInputs = () => {
      markLocationAdjusted(location, arrayIndex);
      ['lat', 'lon'].forEach(key => {
        const input = document.querySelector(`[data-location-index="${arrayIndex}"][data-coordinate="${key}"]`);
        if (input) input.value = Number(location[key]).toFixed(6);
      });
      const link = document.querySelector(`[data-location-map-link="${arrayIndex}"]`);
      if (link) link.href = `https://www.openstreetmap.org/?mlat=${encodeURIComponent(location.lat)}&mlon=${encodeURIComponent(location.lon)}#map=18/${encodeURIComponent(location.lat)}/${encodeURIComponent(location.lon)}`;
    };
    const updateVisual = () => {
      const next = point(location);
      circle.setAttribute('cx', next.x);
      circle.setAttribute('cy', next.y);
      text.setAttribute('x', next.x);
      text.setAttribute('y', next.y + 5);
      title.textContent = `${location.name}: ${Number(location.lat).toFixed(5)}, ${Number(location.lon).toFixed(5)}`;
      if (routeLine) routeLine.setAttribute('points', valid.map(item => {
        const itemPoint = point(item);
        return `${itemPoint.x},${itemPoint.y}`;
      }).join(' '));
    };
    const updateFromClientPoint = event => {
      const screenPoint = svg.createSVGPoint();
      screenPoint.x = event.clientX;
      screenPoint.y = event.clientY;
      const svgPoint = screenPoint.matrixTransform(svg.getScreenCTM().inverse());
      const xRatio = Math.max(0, Math.min(1, (svgPoint.x - 55) / 530));
      const yRatio = Math.max(0, Math.min(1, (365 - svgPoint.y) / 310));
      location.lon = minLon + xRatio * lonSpan;
      location.lat = minLat + yRatio * latSpan;
      updateCoordinateInputs();
      updateVisual();
    };
    group.addEventListener('pointerdown', event => {
      event.preventDefault();
      group.classList.add('dragging');
      updateFromClientPoint(event);
      const move = moveEvent => updateFromClientPoint(moveEvent);
      const finish = () => {
        group.classList.remove('dragging');
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', finish);
        group.focus();
      };
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', finish, { once: true });
    });
    group.addEventListener('keydown', event => {
      if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return;
      event.preventDefault();
      const amount = event.shiftKey ? 0.002 : 0.00025;
      if (event.key === 'ArrowUp') location.lat = Math.min(90, Number(location.lat) + amount);
      if (event.key === 'ArrowDown') location.lat = Math.max(-90, Number(location.lat) - amount);
      if (event.key === 'ArrowLeft') location.lon = Math.max(-180, Number(location.lon) - amount);
      if (event.key === 'ArrowRight') location.lon = Math.min(180, Number(location.lon) + amount);
      updateCoordinateInputs();
      updateVisual();
    });
  });
}

function renderLocationConfirmation(locations) {
  confirmedLocations = locations.map((location, index) => ({
    ...location,
    kind: location.kind || (index === 0 ? 'start' : 'stop'),
    index: location.kind === 'start' ? null : Number(location.index ?? index - 1),
    lat: Number(location.lat),
    lon: Number(location.lon),
  }));
  const list = document.querySelector('#location-list');
  list.replaceChildren();
  confirmedLocations.forEach((location, arrayIndex) => {
    const row = document.createElement('article');
    row.className = 'location-row';
    const identity = document.createElement('div');
    identity.className = 'location-identity';
    const pin = document.createElement('span');
    pin.className = 'location-pin';
    pin.textContent = location.kind === 'start' ? 'S' : String(Number(location.index) + 1);
    const copy = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = location.name;
    const address = document.createElement('span');
    address.textContent = location.address;
    const provenance = document.createElement('small');
    provenance.className = location.verified ? 'verified-location' : '';
    provenance.dataset.locationProvenance = String(arrayIndex);
    provenance.textContent = location.verified ? '✓ Verified location' : `Check pin${location.source ? ` · ${location.source}` : ''}`;
    copy.append(name, address, provenance);
    identity.append(pin, copy);

    const coordinates = document.createElement('div');
    coordinates.className = 'coordinate-fields';
    [['Latitude', 'lat'], ['Longitude', 'lon']].forEach(([labelText, key]) => {
      const label = document.createElement('label');
      const labelSpan = document.createElement('span');
      labelSpan.textContent = labelText;
      const input = document.createElement('input');
      input.type = 'number';
      input.step = '0.000001';
      input.min = key === 'lat' ? '-90' : '-180';
      input.max = key === 'lat' ? '90' : '180';
      input.required = true;
      input.value = Number(location[key]).toFixed(6);
      input.dataset.locationIndex = String(arrayIndex);
      input.dataset.coordinate = key;
      input.setAttribute('aria-label', `${location.name} ${labelText.toLowerCase()}`);
      input.addEventListener('input', () => {
        confirmedLocations[arrayIndex][key] = Number(input.value);
        markLocationAdjusted(confirmedLocations[arrayIndex], arrayIndex);
        renderLocationMap();
      });
      label.append(labelSpan, input);
      coordinates.append(label);
    });
    const mapLink = document.createElement('a');
    mapLink.className = 'coordinate-map-link';
    mapLink.target = '_blank';
    mapLink.rel = 'noopener';
    mapLink.dataset.locationMapLink = String(arrayIndex);
    mapLink.href = `https://www.openstreetmap.org/?mlat=${encodeURIComponent(location.lat)}&mlon=${encodeURIComponent(location.lon)}#map=18/${encodeURIComponent(location.lat)}/${encodeURIComponent(location.lon)}`;
    mapLink.textContent = 'Inspect pin ↗';
    coordinates.append(mapLink);
    row.append(identity, coordinates);
    list.append(row);
  });
  renderLocationMap();
  locationsConfirmed = true;
  document.querySelector('#location-confirmation').hidden = false;
  document.querySelector('#build-button-label').textContent = 'Confirm locations & build';
  document.querySelector('#location-confirmation').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

async function confirmLocations() {
  closeAllAddressSearches();
  setBuildBusy(true, 'Finding locations…');
  const response = await readJson(await fetch('/api/geocode', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(requestPayload(false)),
  }));
  if (!Array.isArray(response.locations) || !response.locations.length) {
    throw new Error('No locations were returned. Check the street addresses and try again.');
  }
  renderLocationConfirmation(response.locations);
  const verifiedCount = response.locations.filter(location => location.verified).length;
  showToast(verifiedCount === response.locations.length ? 'All locations matched verified local pins.' : 'Locations found. Check each pin before building.');
}

async function pollJob(id) {
  activeJobId = id;
  for (;;) {
    await new Promise(resolve => window.setTimeout(resolve, 1300));
    const job = await readJson(await fetch(`/api/jobs/${encodeURIComponent(id)}`, { cache: 'no-store' }));
    document.querySelector('#progress-message').textContent = job.message || 'Comparing route alternatives';
    if (job.status === 'complete') {
      showResults(job.result, id);
      loadHistory();
      return;
    }
    if (job.status === 'failed') throw new Error(job.error || job.message);
  }
}

function percent(value) { return value == null ? 'Unavailable' : `${Number(value).toFixed(1)}%`; }
function number(value, digits = 1) { return value == null ? '—' : Number(value).toFixed(digits); }

function normalizeAlternatives(result) {
  if (Array.isArray(result.alternatives) && result.alternatives.length) {
    const alternatives = [...result.alternatives];
    if (result.selectedCandidate && !alternatives.some(candidate => candidate.candidateId === result.selectedCandidate.candidateId)) {
      const selected = result.selectedCandidate;
      const badges = selected.badges || selected.recommendationBadges || [selected.name || 'Generated alternative'];
      alternatives.unshift({
        ...selected,
        label: selected.label || selected.name || 'Generated alternative',
        badges,
        description: selected.description || 'A distinct generated route selected to reduce the warned stage.',
      });
    }
    return alternatives;
  }
  return [{
    candidateId: result.candidateId || 'winner',
    label: 'Balanced',
    description: 'Best overall route found by the builder.',
    ...result,
  }];
}

function candidateTheme(candidate, index) {
  const label = String(candidate.label || '').toLowerCase();
  if (label.includes('safe')) return { icon: '♢', tone: 'safe' };
  if (label.includes('distance')) return { icon: '◎', tone: 'distance' };
  return { icon: index === 1 ? '◆' : '◇', tone: 'balanced' };
}

function renderRouteOptions(alternatives) {
  const container = document.querySelector('#route-options');
  container.replaceChildren();
  alternatives.forEach((candidate, index) => {
    const theme = candidateTheme(candidate, index);
    const card = document.createElement('button');
    card.type = 'button';
    card.className = `route-option ${theme.tone}`;
    card.dataset.candidateId = candidate.candidateId;
    card.setAttribute('role', 'radio');
    card.setAttribute('aria-checked', String(candidate.candidateId === selectedCandidateId));
    if (candidate.candidateId === selectedCandidateId) card.classList.add('selected');

    const header = document.createElement('span');
    header.className = 'route-option-header';
    const icon = document.createElement('span');
    icon.className = 'route-option-icon';
    icon.textContent = theme.icon;
    const title = document.createElement('span');
    const strong = document.createElement('strong');
    strong.textContent = candidate.label || `Option ${index + 1}`;
    const selected = document.createElement('small');
    selected.className = 'selected-label';
    selected.textContent = candidate.candidateId === selectedCandidateId ? 'Selected for export' : 'Select this route';
    title.append(strong, selected);
    header.append(icon, title);

    const badges = document.createElement('span');
    badges.className = 'route-option-badges';
    const badgeValues = Array.isArray(candidate.badges) && candidate.badges.length
      ? candidate.badges
      : [candidate.label || `Option ${index + 1}`];
    [...new Map(badgeValues.map(value => {
      const text = typeof value === 'string' ? value : value.label;
      return [String(text).toLowerCase(), text];
    })).values()].forEach(value => {
      const badge = document.createElement('span');
      badge.textContent = value;
      badges.append(badge);
    });
    if (Array.isArray(candidate.warnings) && candidate.warnings.length) {
      const badge = document.createElement('span');
      badge.className = 'warning-badge';
      badge.textContent = `${candidate.warnings.length} warning${candidate.warnings.length === 1 ? '' : 's'}`;
      badges.append(badge);
    }

    const description = document.createElement('span');
    description.className = 'route-option-description';
    description.textContent = candidate.description || 'A different balance of distance, comfort, and directness.';
    const stats = document.createElement('span');
    stats.className = 'route-option-stats';
    stats.innerHTML = `<span><strong>${number(candidate.distanceMiles, 1)}</strong> mi</span><span><strong>${candidate.climbingFeet == null ? '—' : Math.round(Number(candidate.climbingFeet)).toLocaleString()}</strong> ft up</span><span><strong>${percent(candidate.majorRoadPercent)}</strong> major</span><span><strong>${percent(candidate.bikeInfrastructurePercent)}</strong> bike</span>`;
    card.append(header, badges, description, stats);
    card.addEventListener('click', () => selectCandidate(candidate.candidateId));
    container.append(card);
  });
}

function warningText(warning) {
  if (typeof warning === 'string') return warning;
  return warning?.message || warning?.description || warning?.label || 'Route quality warning';
}

function stageName(stage, index) {
  const from = stage.fromName || stage.startName || stage.from || stage.origin;
  const to = stage.toName || stage.endName || stage.to || stage.destination;
  return from && to ? `${from} → ${to}` : stage.name || `Stage ${index + 1}`;
}

function renderStages(candidate) {
  const container = document.querySelector('#stage-list');
  container.replaceChildren();
  const routeWarnings = Array.isArray(candidate.warnings) ? candidate.warnings : [];
  if (routeWarnings.length) {
    const summary = document.createElement('div');
    summary.className = 'route-warning-summary';
    const title = document.createElement('strong');
    title.textContent = 'Route-level warnings';
    const list = document.createElement('ul');
    routeWarnings.forEach(warning => {
      const item = document.createElement('li');
      item.textContent = warningText(warning);
      list.append(item);
    });
    summary.append(title, list);
    container.append(summary);
  }
  const stages = Array.isArray(candidate.stages) ? candidate.stages : [];
  if (!stages.length) {
    const empty = document.createElement('p');
    empty.className = 'empty-state';
    empty.textContent = 'No stage-level warnings were reported for this route.';
    container.append(empty);
    return;
  }
  stages.forEach((stage, index) => {
    const warnings = Array.isArray(stage.warnings) ? stage.warnings : [];
    const article = document.createElement('article');
    article.className = `stage-row ${warnings.length ? 'has-warning' : ''}`;
    const marker = document.createElement('span');
    marker.className = 'stage-marker';
    marker.textContent = String(index + 1);
    const content = document.createElement('div');
    content.className = 'stage-content';
    const heading = document.createElement('div');
    heading.className = 'stage-heading';
    const title = document.createElement('strong');
    title.textContent = stageName(stage, index);
    const distance = document.createElement('span');
    distance.textContent = stage.distanceMiles == null ? '' : `${number(stage.distanceMiles, 1)} mi`;
    heading.append(title, distance);
    const metrics = document.createElement('p');
    const metricParts = [];
    if (stage.majorRoadPercent != null) metricParts.push(`${percent(stage.majorRoadPercent)} major roads`);
    if (stage.bikeInfrastructurePercent != null) metricParts.push(`${percent(stage.bikeInfrastructurePercent)} bike infrastructure`);
    metrics.textContent = metricParts.join(' · ') || 'No detailed segment metrics';
    content.append(heading, metrics);
    if (warnings.length) {
      const list = document.createElement('ul');
      warnings.forEach(warning => {
        const item = document.createElement('li');
        item.textContent = warningText(warning);
        list.append(item);
      });
      content.append(list);
    } else {
      const clear = document.createElement('span');
      clear.className = 'stage-clear';
      clear.textContent = '✓ No warnings';
      content.append(clear);
    }
    const action = document.createElement('div');
    action.className = 'stage-action';
    if (warnings.length) {
      const avoid = document.createElement('button');
      avoid.type = 'button';
      avoid.className = 'button secondary compact avoid-stage';
      avoid.textContent = 'Avoid this stage';
      const warningId = stage.warningId || warnings.find(warning => typeof warning === 'object' && warning.id)?.id;
      const actionStatus = document.createElement('p');
      actionStatus.className = 'stage-action-status';
      actionStatus.hidden = true;
      avoid.addEventListener('click', () => avoidStage(candidate.candidateId, index, warningId, avoid, actionStatus));
      action.append(avoid, actionStatus);
    } else {
      const noAction = document.createElement('span');
      noAction.className = 'stage-no-action';
      noAction.textContent = 'No change needed';
      action.append(noAction);
    }
    article.append(marker, content, action);
    container.append(article);
  });
}

function renderDownloads(candidate) {
  const downloads = document.querySelector('#downloads');
  downloads.replaceChildren();
  Object.entries(candidate.downloads || currentResult.downloads || {}).forEach(([label, url]) => {
    const link = document.createElement('a');
    const primary = label === 'GPX' || label === 'GPX (universal)';
    link.className = primary ? 'button primary compact' : 'button secondary compact';
    link.href = url;
    link.download = '';
    link.textContent = primary ? 'Download selected GPX' : label;
    downloads.append(link);
  });
}

function renderSelectedCandidate() {
  const alternatives = normalizeAlternatives(currentResult);
  const candidate = alternatives.find(option => option.candidateId === selectedCandidateId) || alternatives[0];
  selectedCandidateId = candidate.candidateId;
  document.querySelector('#metric-distance').textContent = candidate.distanceMiles == null ? '—' : `${number(candidate.distanceMiles, 2)} mi`;
  document.querySelector('#metric-climbing').textContent = candidate.climbingFeet == null ? '—' : `${Math.round(Number(candidate.climbingFeet)).toLocaleString()} ft`;
  document.querySelector('#metric-score').textContent = number(candidate.score, 1);
  document.querySelector('#metric-bike').textContent = percent(candidate.bikeInfrastructurePercent);
  document.querySelector('#metric-major').textContent = percent(candidate.majorRoadPercent);
  document.querySelector('#metric-repeated').textContent = percent(candidate.repeatedRoadPercent);
  document.querySelector('#metric-zigzags').textContent = candidate.zigzagCount == null ? '—' : String(candidate.zigzagCount);
  const map = document.querySelector('#result-map');
  const mapUrl = candidate.mapUrl || currentResult.mapUrl;
  if (mapUrl && map.getAttribute('src') !== mapUrl) map.src = mapUrl;
  showingComparisonMap = false;
  document.querySelector('#map-view-title').textContent = `${candidate.label || 'Selected'} route`;
  document.querySelector('#map-view-description').textContent = 'Warning overlays are shown in red.';
  const comparisonToggle = document.querySelector('#comparison-map-toggle');
  comparisonToggle.hidden = !currentResult.comparisonMapUrl;
  comparisonToggle.textContent = 'Compare all route layers';
  renderDownloads(candidate);
  renderRouteOptions(alternatives);
  renderStages(candidate);
}

function showResults(result, jobId = activeJobId) {
  activeJobId = jobId;
  currentResult = result;
  selectedCandidateId = result.selectedCandidateId || normalizeAlternatives(result)[0].candidateId;
  document.querySelector('#progress').hidden = true;
  document.querySelector('#error-card').hidden = true;
  const section = document.querySelector('#results');
  section.hidden = false;
  document.querySelector('#result-name').textContent = result.name;
  renderSelectedCandidate();
  section.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function selectCandidate(candidateId) {
  if (!currentResult || candidateId === selectedCandidateId) return;
  const previous = selectedCandidateId;
  selectedCandidateId = candidateId;
  renderSelectedCandidate();
  try {
    const response = await readJson(await fetch(`/api/jobs/${encodeURIComponent(activeJobId)}/select`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ candidateId }),
    }));
    const nextResult = response.result || (response.alternatives ? response : null);
    if (nextResult) showResults(nextResult, activeJobId);
    showToast('Route selected. Downloads now use this option.');
    loadHistory();
  } catch (error) {
    selectedCandidateId = previous;
    renderSelectedCandidate();
    showToast(error.message, 'error');
  }
}

async function avoidStage(candidateId, stageIndex, warningId, button, status) {
  button.disabled = true;
  button.textContent = 'Finding another way…';
  status.hidden = true;
  try {
    let switched = false;
    const constraint = warningId ? { candidateId, warningId } : { candidateId, stageIndex: stageIndex + 1 };
    const response = await readJson(await fetch(`/api/jobs/${encodeURIComponent(activeJobId)}/avoid-stage`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(constraint),
    }));
    if (Object.prototype.hasOwnProperty.call(response, 'alternative') && response.alternative === null) {
      status.textContent = response.reason || 'No genuinely different route was found for this stage.';
      status.hidden = false;
      showToast('No avoiding route is available yet.', 'notice');
      return;
    }
    const nextJobId = response.jobId || (response.status && response.id) || null;
    if (nextJobId) {
      document.querySelector('#results').hidden = true;
      document.querySelector('#progress').hidden = false;
      document.querySelector('#progress-message').textContent = 'Finding a better stage';
      await pollJob(nextJobId);
      switched = true;
    } else if (response.result || response.alternatives) {
      showResults(response.result || response, activeJobId);
      switched = true;
    } else if (response.alternative || response.selectedCandidate) {
      const alternative = response.alternative || response.selectedCandidate;
      const alternatives = normalizeAlternatives(currentResult).filter(option => option.candidateId !== alternative.candidateId);
      currentResult = { ...currentResult, alternatives: [...alternatives, alternative] };
      selectedCandidateId = alternative.candidateId;
      renderSelectedCandidate();
      switched = true;
    }
    if (switched) {
      showToast('Switched to a generated route that avoids or reduces this stage.');
    } else {
      status.textContent = response.reason || 'The builder did not return a different route.';
      status.hidden = false;
    }
  } catch (error) {
    status.textContent = error.message;
    status.hidden = false;
    showToast(error.message, 'error');
  } finally {
    button.disabled = false;
    button.textContent = 'Avoid this stage';
  }
}

function historyDate(value) {
  if (!value) return '';
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? '' : date.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

function renderHistory(rides) {
  const container = document.querySelector('#ride-history');
  container.replaceChildren();
  if (!rides.length) {
    const empty = document.createElement('p');
    empty.className = 'empty-state';
    empty.textContent = 'No saved rides yet. Your completed builds will appear here.';
    container.append(empty);
    return;
  }
  rides.slice(0, 8).forEach(ride => {
    const article = document.createElement('article');
    article.className = 'history-row';
    const copy = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = ride.name || 'Untitled ride';
    const detail = document.createElement('span');
    const parts = [];
    if (ride.distanceMiles != null) parts.push(`${number(ride.distanceMiles, 1)} mi`);
    if (historyDate(ride.createdAt || ride.updatedAt)) parts.push(historyDate(ride.createdAt || ride.updatedAt));
    detail.textContent = parts.join(' · ') || 'Saved locally';
    copy.append(name, detail);
    const actions = document.createElement('div');
    actions.className = 'history-actions';
    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'text-button';
    open.textContent = 'Open';
    open.addEventListener('click', () => openSavedRide(ride.id));
    actions.append(open);
    if (ride.mapUrl) {
      const map = document.createElement('a');
      map.href = ride.mapUrl;
      map.textContent = 'Map';
      actions.append(map);
    }
    const gpxUrl = ride.gpxUrl || ride.downloads?.['GPX (universal)'] || ride.downloads?.GPX;
    if (gpxUrl) {
      const gpx = document.createElement('a');
      gpx.href = gpxUrl;
      gpx.download = '';
      gpx.textContent = 'GPX';
      actions.append(gpx);
    }
    article.append(copy, actions);
    container.append(article);
  });
}

async function openSavedRide(rideId) {
  try {
    const ride = await readJson(await fetch(`/api/rides/${encodeURIComponent(rideId)}`, { cache: 'no-store' }));
    if (ride.status !== 'complete' || !ride.result) throw new Error('This saved ride is incomplete and cannot be reopened.');
    showResults(ride.result, ride.id);
    showToast('Saved ride opened.');
  } catch (error) {
    showToast(error.message, 'error');
  }
}

async function loadHistory() {
  const container = document.querySelector('#ride-history');
  try {
    const payload = await readJson(await fetch('/api/rides', { cache: 'no-store' }));
    renderHistory(Array.isArray(payload) ? payload : payload.rides || []);
  } catch (error) {
    container.innerHTML = '<p class="empty-state">Saved rides are temporarily unavailable.</p>';
  }
}

function showError(error) {
  document.querySelector('#progress').hidden = true;
  const card = document.querySelector('#error-card');
  document.querySelector('#error-message').textContent = error.message;
  card.hidden = false;
  card.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

async function initialize() {
  try {
    configuration = await readJson(await fetch('/api/config', { cache: 'no-store' }));
    document.querySelector('#provider-warning').hidden = configuration.providerConfigured;
    document.querySelector('#build-button').disabled = !configuration.providerConfigured;
    document.querySelector('#current-card').hidden = !configuration.currentRouteAvailable;
    if (configuration.currentRoute) {
      document.querySelector('#current-route-summary').textContent =
        `${Number(configuration.currentRoute.distanceMiles).toFixed(2)} miles · ${configuration.currentRoute.stageCount} stages`;
    }
  } catch (error) {
    showError(error);
  }
  configureAddressProviderFallback(configuration?.providerConfigured);
  addStop();
  loadHistory();
}

document.querySelector('#add-stop').addEventListener('click', () => { addStop(); invalidateLocations(); });
document.querySelector('#load-preset').addEventListener('click', loadPreset);
document.querySelector('#target-miles').addEventListener('input', () => updateTarget(true));
['#preferred-min-miles', '#preferred-max-miles'].forEach(selector => {
  document.querySelector(selector).addEventListener('input', () => { distanceBoundsTouched = true; });
});
document.querySelector('#distance-priority').addEventListener('change', updateDistancePriorityNote);
['#ride-name', '#route-shape', '#optimize-order'].forEach(selector => {
  document.querySelector(selector).addEventListener('input', clearPreset);
});
document.querySelector('#start-name').addEventListener('input', () => invalidateLocations());
setupAddressAutocomplete(document.querySelector('#start-address'));
document.querySelector('#address-provider-fallback').addEventListener('change', () => {
  updateAddressProviderDisclosure();
  resetAddressSearchResults();
});
document.querySelector('#edit-addresses').addEventListener('click', () => invalidateLocations(false));
document.querySelector('#refresh-history').addEventListener('click', loadHistory);
document.querySelector('#comparison-map-toggle').addEventListener('click', () => {
  if (!currentResult?.comparisonMapUrl) return;
  const candidate = normalizeAlternatives(currentResult).find(option => option.candidateId === selectedCandidateId);
  showingComparisonMap = !showingComparisonMap;
  document.querySelector('#result-map').src = showingComparisonMap
    ? currentResult.comparisonMapUrl
    : candidate?.mapUrl || currentResult.mapUrl;
  document.querySelector('#map-view-title').textContent = showingComparisonMap ? 'All route layers' : `${candidate?.label || 'Selected'} route`;
  document.querySelector('#map-view-description').textContent = showingComparisonMap
    ? 'Use the map control to toggle each route on and off.'
    : 'Warning overlays are shown in red.';
  document.querySelector('#comparison-map-toggle').textContent = showingComparisonMap ? 'Show selected route' : 'Compare all route layers';
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  closeAllAddressSearches();
  document.querySelector('#error-card').hidden = true;
  try {
    if (!locationsConfirmed) {
      await confirmLocations();
      return;
    }
    document.querySelector('#results').hidden = true;
    document.querySelector('#result-map').removeAttribute('src');
    document.querySelector('#progress').hidden = false;
    document.querySelector('#progress-message').textContent = 'Starting your build';
    setBuildBusy(true, 'Building ride…');
    const job = await readJson(await fetch('/api/build', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(requestPayload(true)),
    }));
    await pollJob(job.id);
  } catch (error) {
    showError(error);
  } finally {
    setBuildBusy(false, locationsConfirmed ? 'Build with these locations' : 'Review locations');
  }
});

initialize();
}
