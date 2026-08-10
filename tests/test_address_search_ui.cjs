const assert = require('node:assert/strict');
const test = require('node:test');

const {
  addressProviderControlState,
  addressSearchRequest,
  clearedGeneratedStopName,
  generatedStopName,
  nextAddressOptionIndex,
  selectedAddressForValue,
  serializeStopAddressPayload,
} = require('../src/ridebuilder/web_assets/app.js');

test('keyboard navigation selects and bounds address options', () => {
  assert.equal(nextAddressOptionIndex(-1, 3, 'ArrowDown'), 0);
  assert.equal(nextAddressOptionIndex(-1, 3, 'ArrowUp'), 2);
  assert.equal(nextAddressOptionIndex(0, 3, 'ArrowUp'), 0);
  assert.equal(nextAddressOptionIndex(1, 3, 'ArrowDown'), 2);
  assert.equal(nextAddressOptionIndex(2, 3, 'ArrowDown'), 2);
  assert.equal(nextAddressOptionIndex(0, 0, 'ArrowDown'), -1);
});

test('edited address text invalidates a previously selected coordinate', () => {
  const selected = {
    address: '7400 Quailwood Dr, Bakersfield, CA 93309',
    lat: 35.35,
    lon: -119.09,
  };
  assert.equal(
    selectedAddressForValue(selected, '  7400 Quailwood Dr,  Bakersfield, CA 93309  '),
    selected,
  );
  assert.equal(selectedAddressForValue(selected, '7401 Quailwood Dr, Bakersfield, CA'), null);
});

test('reordered stops retain their own coordinate provenance in the payload', () => {
  const first = {
    name: 'First',
    address: '100 First St',
    coordinate: { lat: 35.1, lon: -119.1, source: 'local catalog', verified: true },
  };
  const second = {
    name: 'Second',
    address: '200 Second St',
    coordinate: { lat: 35.2, lon: -119.2, source: 'graphhopper geocoder', verified: false },
  };

  const payload = serializeStopAddressPayload([second, first]);

  assert.deepEqual(payload.map(stop => stop.name), ['Second', 'First']);
  assert.deepEqual(payload[0], {
    name: 'Second',
    address: '200 Second St',
    lat: 35.2,
    lon: -119.2,
    coordinate_source: 'graphhopper geocoder',
    coordinate_verified: false,
  });
  assert.equal(payload[1].coordinate_source, 'local catalog');
  assert.equal(payload[1].coordinate_verified, true);
});

test('generated stop names update while manual stop names are preserved', () => {
  assert.deepEqual(generatedStopName('', false, 'Quailwood Park'), {
    value: 'Quailwood Park',
    generated: true,
  });
  assert.deepEqual(generatedStopName('Old suggestion', true, 'New suggestion'), {
    value: 'New suggestion',
    generated: true,
  });
  assert.deepEqual(generatedStopName('My meetup spot', false, 'Provider label'), {
    value: 'My meetup spot',
    generated: false,
  });
  assert.deepEqual(clearedGeneratedStopName('Provider label', true), {
    value: '',
    generated: false,
  });
  assert.deepEqual(clearedGeneratedStopName('My meetup spot', false), {
    value: 'My meetup spot',
    generated: false,
  });
});

test('address requests carry explicit provider fallback consent', () => {
  assert.deepEqual(addressSearchRequest('7400 Quailwood', true), {
    query: '7400 Quailwood',
    limit: 5,
    provider_fallback: true,
  });
  assert.equal(addressSearchRequest('7400 Quailwood', false).provider_fallback, false);
  assert.deepEqual(addressProviderControlState(true), { checked: true, disabled: false });
  assert.deepEqual(addressProviderControlState(false), { checked: false, disabled: true });
});
