// The shell of a playground in the page (web/js/workspace/terminal.js), over a small DOM with the libraries of the CDN as stubs that load
// when a test says: a shell let go while they load makes no terminal and opens no stream, and one that is gone stops following the
// theme, so that nothing keeps it.
import assert from "node:assert/strict";
import { test } from "node:test";

import { flush, installDom } from "./dom-stub.mjs";

const page = installDom();
const made = [], streams = [];
// A terminal counts the times its colors are set after it was made
globalThis.Terminal = class {
  constructor() {
    const term = this;
    Object.assign(this, { recolored: 0, options: { set theme(value) { term.recolored += 1; } } });
    made.push(this);
  }
  loadAddon() {}
  open() {}
  onData() {}
  onResize() {}
  dispose() {}
};
globalThis.FitAddon = { FitAddon: class { fit() {} } };
globalThis.EventSource = class { constructor(url) { streams.push(url); } addEventListener() {} close() {} };
const { Shell } = await import("../../../web/js/workspace/terminal.js");

// The script and the stylesheets of the CDN, which the browser would load: they are, at once, when a test says
const loaded = () => page.doc.head.querySelectorAll("script, link").forEach((el) => el.onload?.());
const screen = () => {
  const body = page.doc.createElement("div");
  page.body.append(body);
  return body;
};

test("a shell let go while the libraries load makes no terminal and opens no stream", async () => {
  const shell = new Shell(screen(), "acme", () => {});
  const connecting = shell.connect();
  shell.dispose();   // its container stopped: the panel keeps its element
  loaded();
  await connecting;
  assert.deepEqual([made.length, streams.length], [0, 0]);
});

test("a shell that is gone no longer follows the system's theme", async () => {
  for (const id of ["acme", "acme"]) {
    const shell = new Shell(screen(), id, () => {});
    await shell.connect();
    shell.dispose();
  }
  page.setMedia("(prefers-color-scheme: dark)", true);
  assert.deepEqual(made.map((term) => term.recolored), [0, 0], "no terminal that is gone has its colors set");
  const live = new Shell(screen(), "acme", () => {});
  await live.connect();
  page.setMedia("(prefers-color-scheme: dark)", false);
  assert.deepEqual(made.map((term) => term.recolored), [0, 0, 1], "the one on screen does");
  live.dispose();
  await flush();
});
