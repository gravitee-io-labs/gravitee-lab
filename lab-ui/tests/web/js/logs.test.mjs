// The services picker of Logs (web/js/pages/logs.js), run for real over a small DOM: its sections are the platform's groups, then the
// playground and the add-ons that are on or run. The gateway of an add-on belongs to the group that runs its image (the state's
// `gateway.group`, which the server tells from the images): the Hybrid gateway and its Redis are listed in API Management, after its
// own services, the gateway first, and in no section of their own; another add-on keeps its own. Download saves the lines shown.
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { flush, installDom, reply, text, saving } from "./dom-stub.mjs";

mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
const page = installDom();
const streams = [];   // the streams of logs the page opened, the last one last
globalThis.EventSource = class {
  constructor() { this.on = {}; streams.push(this); }
  close() {}
  addEventListener(type, fn) { this.on[type] = fn; }
};

const { store } = await import("../../../web/js/core.js");
const { Combo } = await import("../../../web/js/components/combo.js");
const { logsPage, selectLogs } = await import("../../../web/js/pages/logs.js");
Combo.init();

const RUNNING = { key: "running", label: "Running", running: true };
const OFF = { key: "absent", label: "Not created", running: false };
const service = (label, state = RUNNING, registry = "graviteeio") => ({ label, name: label, state, registry });
const group = (id, name, services) => ({ id, name, services });
const addon = (id, name, services, more = {}) => ({ kind: "addon", id, name, services, on: false, up: true, gateway: null, ...more });
const HYSSOP = addon("hyssop", "Hybrid gateway", ["hyssop-redis", "apim-hyssop-gateway"], {
  gateway: { platform: "cloud", service: "apim-hyssop-gateway", token: "HYSSOP_CLOUD_TOKEN", domains: [], group: "api-management" } });

function state(addons) {
  store.state = {
    blind: false, wait: "", docker: { error: null },
    platform: { groups: [group("api-management", "API Management", ["apim-gateway", "apim-management-api"]),
      group("databases", "Databases", ["mongodb", "redis"])], start: { needed: false }, apply: { needed: false } },
    playgrounds: [{ kind: "playground", id: "acme-hostels-api", name: "Acme Hostels API", services: ["acme-hostels-api"], on: false, up: true }],
    setups: [], addons,
    services: {
      "apim-gateway": service("Gateway"), "apim-management-api": service("Management API"),
      mongodb: service("MongoDB", RUNNING, null), redis: service("Redis", RUNNING, null),
      "acme-hostels-api": service("Acme Hostel API", RUNNING, null),
      "apim-hyssop-gateway": service("Hybrid gateway"), "hyssop-redis": service("Hybrid gateway Redis", RUNNING, null),
      jade: service("Jade", RUNNING, null), "jade-off": service("Jade agent", OFF, null),
    },
  };
}

const section = page.doc.createElement("section");
page.doc.body.append(section);
logsPage.init(section);

// The picker as it lists: each section's title and the ids of its services, in order
async function sections() {
  section.querySelector("#log-services").click();
  await flush();
  const listed = [];
  for (const el of page.doc.querySelector("#combo-list").children) {
    if (el.classList.contains("combo-group")) listed.push([text(el), []]);
    else if (el.classList.contains("combo-subgroup")) listed.at(-1)[1].push(`# ${text(el)}`);   // a title inside the section
    else if (el.classList.contains("combo-option")) listed.at(-1)[1].push(text(el.querySelector(".age")));
  }
  Combo.close();
  return listed;
}

test("the Hybrid gateway and its Redis are a part of the one API Management section, under a title of their own, its gateway first, and in no section of their own", async () => {
  state([HYSSOP, addon("jade", "Jade", ["jade", "jade-off"])]);
  logsPage.render(store.state);
  assert.deepEqual(await sections(), [
    ["API Management", ["apim-gateway", "apim-management-api", "# Hybrid gateway", "apim-hyssop-gateway", "hyssop-redis"]],
    ["Databases", ["mongodb", "redis"]],   // the Redis of the hybrid gateway follows its gateway, not the image it runs
    ["Acme Hostels API", ["acme-hostels-api"]],
    ["Jade", ["jade"]],   // an add-on of no group keeps its section; a service with no container is not offered
  ]);
});

test("its names are the services' own, so that the two gateways of API Management are told apart", async () => {
  state([HYSSOP]);
  section.querySelector("#log-services").click();
  await flush();
  const names = page.doc.querySelectorAll("#combo-list .combo-option .name").map(text);
  Combo.close();
  assert.deepEqual(names.slice(0, 4), ["Gateway", "Management API", "Hybrid gateway", "Hybrid gateway Redis"]);
});

test("an add-on that is off and runs nothing is not listed, in its group or anywhere; one whose service was chosen still is", async () => {
  const off = { ...HYSSOP, up: false };
  state([off]);
  assert.deepEqual((await sections())[0], ["API Management", ["apim-gateway", "apim-management-api"]]);
  assert.ok(!(await sections()).flat(2).some((one) => /Hybrid gateway/.test(one)));
  selectLogs(["hyssop-redis"]);   // chosen before it stopped: it stays, to be unticked, where it belongs
  assert.deepEqual((await sections())[0], ["API Management", ["apim-gateway", "apim-management-api", "# Hybrid gateway", "apim-hyssop-gateway", "hyssop-redis"]]);
  selectLogs([]);
});

test("the section of the gateway says whom it serves, the account and the environment, when a gateway runs for one", async () => {
  state([HYSSOP]);
  store.state.platforms = [{ id: "cloud-eu", name: "Acme Cloud", kind: "cloud", url: "https://eu.cloud.gravitee.io" }];
  store.cloud.checks.set("cloud-eu", { state: "ok", environments: [{ id: "e1", name: "Development" }, { id: "e2", name: "Test" }],
    gateways: [{ id: "g0", name: "other", environmentId: "e2", here: false }, { id: "g1", name: "lab", environmentId: "e1", here: true }] });
  assert.deepEqual((await sections())[0], ["API Management", ["apim-gateway", "apim-management-api", "# Hybrid gateway (Acme Cloud, Development)", "apim-hyssop-gateway", "hyssop-redis"]]);
  // No gateway runs here: the section names the add-on alone
  store.cloud.checks.set("cloud-eu", { state: "ok", environments: [], gateways: [{ id: "g1", name: "lab", environmentId: "e1", here: false }] });
  assert.equal((await sections())[0][1][2], "# Hybrid gateway");
  store.cloud.checks.delete("cloud-eu");
  // An account not checked yet: the picker opens at once and says it is loading, until the account answers
  const asked = [], fetched = globalThis.fetch;
  let answer;
  globalThis.fetch = (path) => { asked.push(path); return new Promise((resolve) => { answer = resolve; }); };
  section.querySelector("#log-services").click();
  await flush();
  assert.equal(text(page.doc.querySelector("#combo-list")), "Loading");
  answer(reply({ state: "ok", environments: [{ id: "e1", name: "Development" }], gateways: [{ id: "g1", name: "lab", environmentId: "e1", here: true }] }));
  await flush();
  assert.ok(page.doc.querySelectorAll("#combo-list .combo-subgroup").map(text).includes("Hybrid gateway (Acme Cloud, Development)"));
  Combo.close();
  assert.deepEqual(asked, ["/api/platforms/cloud-eu/check"]);
  // With no gateway to list, no account is asked: the services are listed at once
  store.cloud.checks.delete("cloud-eu");
  state([addon("jade", "Jade", ["jade"])]);
  store.state.platforms = [{ id: "cloud-eu", name: "Acme Cloud", kind: "cloud", url: "https://eu.cloud.gravitee.io" }];
  assert.deepEqual((await sections()).at(-1), ["Jade", ["jade"]]);
  assert.deepEqual(asked, ["/api/platforms/cloud-eu/check"], "nothing more was asked");
  globalThis.fetch = fetched;
});

test("a gateway whose image no group runs keeps the add-on's own section", async () => {
  state([{ ...HYSSOP, gateway: { ...HYSSOP.gateway, group: null } }]);
  const listed = await sections();
  assert.deepEqual(listed[0], ["API Management", ["apim-gateway", "apim-management-api"]]);
  assert.deepEqual(listed.at(-1), ["Hybrid gateway", ["hyssop-redis", "apim-hyssop-gateway"]]);
});

test("Download saves the lines shown as the services wrote them, without the marks of their restarts, in a file named for when it was saved", async () => {
  state([]);
  selectLogs(["apim-gateway", "redis"]);
  const stream = streams.at(-1), send = (batch) => stream.onmessage({ data: JSON.stringify(batch) });
  send([["apim-gateway", "2026-12-04T10:00:00Z", "INFO started"], ["redis", "2026-12-04T10:00:01Z", "Ready"]]);
  stream.on.restarted({ data: JSON.stringify({ service: "redis", timestamp: "2026-12-04T10:00:02Z" }) });
  send([["redis", "2026-12-04T10:00:03Z", "Ready again"]]);
  const { saved, files, held, restore } = saving(page.doc);
  section.querySelector("#log-download").click();
  restore();
  assert.match(saved[0], /^gravitee-logs-\d{4}-\d\d-\d\dT\d{6}\.log$/);
  assert.deepEqual([files[0].type, await files[0].text()], ["text/plain",
    "2026-12-04T10:00:00Z apim-gateway INFO started\n2026-12-04T10:00:01Z redis Ready\n2026-12-04T10:00:03Z redis Ready again"]);
  assert.equal(held(), 0, "the file's address is let go once saved");
  selectLogs([]);
});
