// Node-link diagram of the submission, drawn with the OASIS STIX visualizer (static/stix2viz,
// https://github.com/oasis-open/cti-stix-visualization) on top of vis-network. Objects that an
// error points at get a red ring; relationships (drawn as edges) that an error points at turn red.
'use strict';

// One entry per diagram on the page: the checker's ('diagram') and the guided builder's
// ('wizard-diagram'). Each has a box, a note and a "show report object_refs" checkbox.
const diagrams = {};
const DIAGRAM_PANELS = {
  diagram: { note: 'diagram-note', refs: 'diagram-report-refs' },
  'wizard-diagram': { note: 'wizard-diagram-note', refs: 'wizard-diagram-report-refs' },
};

// References the visualizer's own list (embeddedRelationships in stix2viz.js) leaves out, by object
// type: [property path, label, direction]. true points the edge from the object holding the reference
// to the object it names; false points it the other way. Left out on purpose: created_by_ref (the
// visualizer has it switched off) and report object_refs (a checkbox, see diagramConfig).
const EXTRA_REFERENCES = {
  'email-message': [['body_multipart.body_raw_ref', 'body-of', false]],
  event: [
    ['next_events_refs', 'next_event', true],
    ['changed_objects.initial_ref', 'changed_by', false],
    ['changed_objects.result_ref', 'resulted_in', true],
  ],
  file: [['extensions.archive-ext.contains_refs', 'contains', true]],
  impact: [
    ['superseded_by_ref', 'superseded_by', true],
    ['sub_impact_refs', 'has_sub_impact', true],
  ],
  'ipv4-addr': [['belongs_to_refs', 'belongs-to', true]],
  'ipv6-addr': [['belongs_to_refs', 'belongs-to', true]],
  malware: [['operating_system_refs', 'runs-on', true]],
  'malware-analysis': [
    ['sample_ref', 'sample-of', false],
    ['host_vm_ref', 'hosted-on', true],
    ['operating_system_ref', 'ran-on', true],
    ['installed_software_refs', 'had-installed', true],
  ],
  'network-traffic': [['extensions.http-request-ext.message_body_data_ref', 'message-body-of', false]],
  process: [
    ['child_refs', 'parent-of', true],
    ['extensions.windows-service-ext.service_dll_refs', 'service-dll-of', false],
  ],
  task: [
    ['next_tasks_refs', 'next_task', true],
    ['changed_objects.initial_ref', 'changed_by', false],
    ['changed_objects.result_ref', 'resulted_in', true],
  ],
};

// Visualizer settings for one drawing: where the icons are, the impact icon's file name, the extra
// references to draw, whether report object_refs are drawn as edges, and readable labels for unnamed
// impacts.
function diagramConfig(objects, showReportRefs) {
  const iconDir = document.querySelector('script[src*="stix2viz.js"]').src.replace(/\/stix2viz\.js.*$/, '/icons');
  const config = {
    iconDir,
    // the icon file for impact is upper-case .PNG; name it so case-sensitive servers find it
    impact: { displayIcon: 'stix2_impact_icon_tiny_round_v1.PNG' },
    userLabels: {},
  };
  for (const [type, references] of Object.entries(EXTRA_REFERENCES)) {
    config[type] = { ...config[type], embeddedRelationships: references };
  }
  if (showReportRefs) {
    // the visualizer leaves report object_refs out by default because they connect to everything
    config.report = { embeddedRelationships: [['object_refs', 'lists', true]] };
  }
  for (const obj of objects) {
    if (obj && obj.type === 'impact' && !obj.name && obj.impact_category) {
      config.userLabels[obj.id] = `${obj.impact_category} impact`;
    }
  }
  return config;
}

// Draw objects into the diagram box boxId, replacing any earlier drawing. flagged is a Set of STIX
// ids to mark in red (the ids the errors point at); onPick(id) is called when the user clicks an
// object or relationship. The arguments are remembered so the diagram can be redrawn when the
// "show report object_refs" checkbox changes. Called by app.js (checker) and builder.js (wizard).
function drawDiagram(objects, flagged, onPick, boxId = 'diagram') {
  const panel = DIAGRAM_PANELS[boxId];
  const diagram = diagrams[boxId] || (diagrams[boxId] = { view: null, last: null });
  diagram.last = { objects, flagged, onPick };
  const box = document.getElementById(boxId);
  const note = document.getElementById(panel.note);
  note.hidden = true;
  if (diagram.view) {
    diagram.view.destroy();
    diagram.view = null;
  }
  box.replaceChildren();
  const objs = (objects || []).filter((o) => o && typeof o === 'object' && typeof o.id === 'string' && typeof o.type === 'string');
  if (!window.stix2viz || !objs.length) {
    box.hidden = true;
    note.textContent = window.stix2viz ? 'No objects to draw.' : 'The diagram library could not be loaded.';
    note.hidden = false;
    return;
  }
  box.hidden = false;
  try {
    const config = diagramConfig(objs, document.getElementById(panel.refs).checked);
    const [nodes, edges, stixIdToObject] = window.stix2viz.makeGraphData(objs, config);
    const red = '#b3261e';
    nodes.update(nodes.getIds().filter((id) => flagged.has(id)).map((id) => ({
      id, borderWidth: 6, color: { border: red, highlight: { border: red } },
    })));
    edges.update(edges.getIds().filter((id) => flagged.has(id)).map((id) => ({
      id, width: 5, color: { color: red, highlight: red },
    })));
    diagram.view = window.stix2viz.makeGraphView(box, nodes, edges, stixIdToObject, config);
    diagram.view.on('click', (params) => {
      const id = params.nodes[0] || params.edges[0];
      if (id && stixIdToObject.has(id) && onPick) onPick(id);
    });
    const skipped = objs.length - nodes.length - edges.get({ filter: (e) => stixIdToObject.has(e.id) }).length;
    if (skipped > 0) {
      note.textContent = `${skipped} object(s) are not drawn (for example, a relationship whose source or target is not in the submission).`;
      note.hidden = false;
    }
  } catch (err) {
    box.hidden = true;
    note.textContent = 'The diagram could not be drawn: ' + (err && err.message ? err.message : String(err));
    note.hidden = false;
  }
}

// Draw a diagram again with the arguments of its last drawing (after a display option changed).
function redrawDiagram(boxId) {
  const d = diagrams[boxId];
  if (d && d.last) drawDiagram(d.last.objects, d.last.flagged, d.last.onPick, boxId);
}

// Redraw a diagram when its "show report object_refs" checkbox is toggled.
document.addEventListener('DOMContentLoaded', () => {
  for (const [boxId, panel] of Object.entries(DIAGRAM_PANELS)) {
    const box = document.getElementById(panel.refs);
    if (box) box.addEventListener('change', () => redrawDiagram(boxId));
  }
});
