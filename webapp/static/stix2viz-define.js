// stix2viz.js is an AMD module: it ends with define(["nbextensions/stix2viz/vis-network"], makeModule).
// This tiny stand-in for an AMD loader lets the unmodified file load from a plain <script> tag:
// it passes in the vis-network global (loaded just before) and keeps the module as window.stix2viz.
'use strict';
window.define = function (deps, factory) {
  window.stix2viz = factory(window.vis);
  delete window.define;
};
window.define.amd = false;
