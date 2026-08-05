const form = document.querySelector('#ride-form');
const stopList = document.querySelector('#stop-list');
const stopTemplate = document.querySelector('#stop-template');
const presetInput = document.querySelector('#preset-id');
let configuration = null;
let distanceBoundsTouched = false;

function addStop(stop = { name: '', address: '' }) {
  const row = stopTemplate.content.firstElementChild.cloneNode(true);
  row.querySelector('.stop-name').value = stop.name;
  row.querySelector('.stop-address').value = stop.address;
  row.querySelector('.remove-stop').addEventListener('click', () => {
    if (stopList.children.length > 1) row.remove();
    renumberStops();
    clearPreset();
  });
  row.querySelector('.move-up').addEventListener('click', () => {
    if (row.previousElementSibling) stopList.insertBefore(row, row.previousElementSibling);
    renumberStops();
    clearPreset();
  });
  row.querySelector('.move-down').addEventListener('click', () => {
    if (row.nextElementSibling) stopList.insertBefore(row.nextElementSibling, row);
    renumberStops();
    clearPreset();
  });
  row.querySelectorAll('input').forEach(input => input.addEventListener('input', clearPreset));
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
  document.querySelector('#start-address').value = preset.startAddress;
  document.querySelector('#target-miles').value = preset.targetMiles;
  document.querySelector('#preferred-min-miles').value = preset.preferredMinimumMiles;
  document.querySelector('#preferred-max-miles').value = preset.preferredMaximumMiles;
  document.querySelector('#distance-priority').value = preset.distancePriority;
  document.querySelector('#route-shape').value = preset.loop ? 'loop' : 'open';
  document.querySelector('#optimize-order').checked = preset.optimizeOrder;
  stopList.replaceChildren();
  preset.stops.forEach(addStop);
  presetInput.value = preset.id;
  distanceBoundsTouched = false;
  updateTarget(false);
  updateDistancePriorityNote();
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

function requestPayload() {
  return {
    name: document.querySelector('#ride-name').value,
    start_name: document.querySelector('#start-name').value,
    start_address: document.querySelector('#start-address').value,
    stops: [...stopList.children].map(row => ({
      name: row.querySelector('.stop-name').value,
      address: row.querySelector('.stop-address').value,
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
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status})`);
  return payload;
}

async function pollJob(id) {
  for (;;) {
    await new Promise(resolve => setTimeout(resolve, 1300));
    const job = await readJson(await fetch(`/api/jobs/${encodeURIComponent(id)}`, { cache: 'no-store' }));
    document.querySelector('#progress-message').textContent = job.message;
    if (job.status === 'complete') return showResults(job.result);
    if (job.status === 'failed') throw new Error(job.error || job.message);
  }
}

function percent(value) { return value == null ? 'Unavailable' : `${Number(value).toFixed(1)}%`; }

function showResults(result) {
  document.querySelector('#progress').hidden = true;
  const section = document.querySelector('#results');
  section.hidden = false;
  document.querySelector('#result-name').textContent = result.name;
  document.querySelector('#metric-distance').textContent = `${result.distanceMiles.toFixed(2)} mi`;
  document.querySelector('#metric-score').textContent = result.score == null ? '—' : Number(result.score).toFixed(1);
  document.querySelector('#metric-bike').textContent = percent(result.bikeInfrastructurePercent);
  document.querySelector('#metric-major').textContent = percent(result.majorRoadPercent);
  document.querySelector('#result-map').src = result.mapUrl;
  const downloads = document.querySelector('#downloads');
  downloads.replaceChildren();
  Object.entries(result.downloads).forEach(([label, url]) => {
    const link = document.createElement('a');
    link.className = label === 'GPX' ? 'button primary compact' : 'button secondary compact';
    link.href = url;
    link.textContent = label === 'GPX' ? 'Download GPX' : label;
    downloads.append(link);
  });
  section.scrollIntoView({ behavior: 'smooth', block: 'start' });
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
  addStop();
}

document.querySelector('#add-stop').addEventListener('click', () => { addStop(); clearPreset(); });
document.querySelector('#load-preset').addEventListener('click', loadPreset);
document.querySelector('#target-miles').addEventListener('input', () => updateTarget(true));
['#preferred-min-miles', '#preferred-max-miles'].forEach(selector => {
  document.querySelector(selector).addEventListener('input', () => { distanceBoundsTouched = true; });
});
document.querySelector('#distance-priority').addEventListener('change', updateDistancePriorityNote);
['#ride-name', '#start-name', '#start-address', '#route-shape', '#optimize-order'].forEach(selector => {
  document.querySelector(selector).addEventListener('input', clearPreset);
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  document.querySelector('#error-card').hidden = true;
  document.querySelector('#results').hidden = true;
  document.querySelector('#result-map').removeAttribute('src');
  document.querySelector('#progress').hidden = false;
  document.querySelector('#progress-message').textContent = 'Starting your build';
  document.querySelector('#build-button').disabled = true;
  try {
    const job = await readJson(await fetch('/api/build', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(requestPayload()),
    }));
    await pollJob(job.id);
  } catch (error) {
    showError(error);
  } finally {
    document.querySelector('#build-button').disabled = !configuration?.providerConfigured;
  }
});

initialize();
