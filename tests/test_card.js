// Exercise the shipped Lovelace card without a browser or Home Assistant.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

let Card;
const sandbox = {
  HTMLElement: class {
    attachShadow() {
      this.shadowRoot = {
        innerHTML: "",
        handlers: {},
        querySelector(selector) {
          const match = selector.match(/^\[data-act="([^"]+)"\]$/);
          if (!match || !this.innerHTML.includes(`data-act="${match[1]}"`)) return null;
          return { addEventListener: (_event, handler) => { this.handlers[match[1]] = handler; } };
        },
        querySelectorAll: () => [],
      };
    }
  },
  customElements: {
    get: () => Card,
    define: (_name, cls) => { Card = cls; },
  },
  window: {},
  console: { info() {}, error(error) { throw error; } },
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,
  "../custom_components/navien_nr40d/www/navien-nr40d-card.js"), "utf8"), sandbox);

function makeCard(stepped, error = null, language = "ko-KR", known = true, verified = stepped, online = true) {
  const calls = [];
  const states = {};
  const entities = {};
  function state(id, value, attributes = {}) {
    states[id] = { state: value, attributes, last_updated: "test" };
    entities[id] = { entity_id: id, device_id: "device", platform: "navien_nr40d" };
  }
  state("climate.navien_boiler", stepped ? "off" : "heat",
    { hvac_action: stepped ? "off" : "heating", current_temperature: 22, temperature: 10 });
  state("switch.navien_power", known ? "on" : "unknown");
  state("binary_sensor.navien_connected", online ? "on" : "off");
  state("binary_sensor.navien_flame", stepped ? "unavailable" : "on");
  state("sensor.navien_mode", known ? (stepped ? "hot_water_only" : "room") : "unknown");
  state("select.navien_heating_mode", known ? (stepped ? "hot_water_only" : "room") : "unknown",
    { options: stepped ? ["room", "water", "hot_water_only"] : ["room", "water"],
      hot_water_only_command_verified: verified });
  if (stepped) {
    state("select.navien_dhw_level", "high", { options: ["low", "medium", "high"], command_verified: verified });
    // Existing registry entry left over from the old integration.
    state("number.navien_dhw_temp", "unavailable");
  } else {
    state("number.navien_dhw_temp", "60", { min: 30, max: 60 });
  }
  if (error) state("sensor.navien_error", error);
  const card = new Card();
  card.setConfig({ device: "device" });
  card.hass = {
    locale: { language }, states, entities,
    callService: (...args) => calls.push(args),
    localize: (key) => key === "component.navien_nr40d.entity.sensor.error.state.e003"
      ? "E003 불꽃 없음 또는 불꽃 감지기 단선" : undefined,
  };
  return { card, calls };
}

function render(...args) {
  return makeCard(...args).card.shadowRoot.innerHTML;
}

const domestic = render(true);
assert.match(domestic, /class="subtitle">온수 전용/);
assert.match(domestic, /<button data-act="mode-hot-water"\s+class="tip-end active"/);
assert.match(domestic, /온수 단계/);
assert.match(domestic, /고온/);
assert.doesNotMatch(domestic, /제어 미검증/);
assert.match(domestic, /data-act="dhw-level-high" class="active"/);
const { card: verifiedCard, calls: verifiedCalls } = makeCard(true);
for (const action of ["mode-hot-water", "dhw-level-low", "dhw-level-medium", "dhw-level-high"]) {
  verifiedCard.shadowRoot.handlers[action]();
}
assert.deepEqual(JSON.parse(JSON.stringify(verifiedCalls)), [
  ["select", "select_option", { entity_id: "select.navien_heating_mode", option: "hot_water_only" }],
  ...["low", "medium", "high"].map((option) => ["select", "select_option",
    { entity_id: "select.navien_dhw_level", option }]),
]);
assert.match(verifiedCard.shadowRoot.innerHTML, /data-act="dhw-level-high" class="active"/);
const { card: unverifiedCard, calls: unverifiedCalls } = makeCard(true, null, "ko-KR", true, false);
assert.match(unverifiedCard.shadowRoot.innerHTML, /data-act="mode-hot-water" disabled/);
assert.match(unverifiedCard.shadowRoot.innerHTML, /제어 미검증/);
assert.doesNotMatch(unverifiedCard.shadowRoot.innerHTML, /data-act="dhw-level-/);
unverifiedCard.shadowRoot.handlers["mode-hot-water"]();
assert.equal(unverifiedCalls.length, 0);
const { card: offlineCard, calls: offlineCalls } = makeCard(true, null, "ko-KR", true, true, false);
assert.match(offlineCard.shadowRoot.innerHTML, /data-act="mode-hot-water" disabled/);
assert.doesNotMatch(offlineCard.shadowRoot.innerHTML, /data-act="dhw-level-/);
offlineCard.shadowRoot.handlers["mode-hot-water"]();
assert.equal(offlineCalls.length, 0);
assert.doesNotMatch(domestic, /data-slider="dhw"/);
assert.doesNotMatch(domestic, /연소 정지/);

const legacy = render(false);
assert.match(legacy, /class="subtitle">난방 중/);
assert.match(legacy, /data-slider="dhw"/);
assert.match(legacy, /60°/);
assert.doesNotMatch(legacy, /제어 미검증/);
console.log("Lovelace domestic and legacy rendering passed");

// Every custom UI locale exposes the same keys; use HA's entity translation for errors.
const keySets = vm.runInContext("Object.values(STRINGS).map(strings => Object.keys(strings).sort().join(','))",
  vm.createContext(sandbox)); // STRINGS is shared with the loaded card script.
assert.ok(keySets.every((keys) => keys === keySets[0]));
assert.match(render(true, "e003"), /E003 불꽃 없음 또는 불꽃 감지기 단선/);
assert.match(render(true, "unavailable"), /오류 상태 미확인/);
assert.doesNotMatch(render(true, "unavailable"), /오류 없음/);
assert.match(render(true, "unknown"), /오류 상태 미확인/);
assert.match(render(true), /연소 상태 미확인/);
assert.match(render(true, null, "ko-KR", false), /class="subtitle">운전 상태 미확인/);
assert.equal(Card.getConfigForm().computeLabel({ name: "device" }), "보일러 기기");
assert.equal(sandbox.window.customCards[0].description, "Navien NR-40D 보일러 카드");
assert.match(render(true, null, "ru"), /Только ГВС/);
assert.match(render(true, null, "en"), /Hot water only/);
console.log("Lovelace language coverage, unknown states and card editor passed");

(async () => {
  let requests = 0;
  const card = new Card();
  const ids = ["sensor.navien_error", "climate.navien_boiler"];
  const hass = {
    locale: { language: "ko-KR" },
    states: {
      [ids[0]]: { state: "e003", attributes: {}, last_updated: "test" },
      [ids[1]]: { state: "heat", attributes: {}, last_updated: "test" },
    },
    entities: Object.fromEntries(ids.map((entity_id) => [entity_id, {
      entity_id, device_id: "device", platform: "navien_nr40d",
    }])),
    async loadBackendTranslation(category, domain) {
      assert.equal(category, "entity");
      assert.equal(domain, "navien_nr40d");
      requests++;
      return (key) => key.includes(".e003") ? "E003 불꽃 없음" : undefined;
    },
  };
  card.setConfig({ device: "device" });
  card.hass = hass;
  await Promise.resolve();
  await Promise.resolve();
  assert.match(card.shadowRoot.innerHTML, /E003 불꽃 없음/);
  card.hass = { ...hass };
  assert.equal(requests, 1);
  console.log("Lovelace backend translations loaded lazily");
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
