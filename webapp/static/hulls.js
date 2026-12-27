// Objects drawn as hulls: a shaded outline around the objects that an object lists in one of its
// properties, such as a report's object_refs, in place of its own node. The caller says which with
// kinds, a list of { type, property }: the STIX type to draw as hulls and the property that holds
// the ids (a list, or a single id). diagram.js has the kinds the page offers.
// The visualizer has no such option, so this draws on the canvas of the vis-network graph below it
// and leaves the library files alone. To use it: pass withoutListed(objects, kinds) to the
// visualizer's makeGraphData, call makeHulls on the result, and showHulls once the view is made.
'use strict';

/**
 * Which objects to draw as hulls.
 *
 * @typedef {Object} HullKind
 * @property {string} type The STIX type of the objects.
 * @property {string} property The property that holds the ids they list (a list, or a single id).
 */

/**
 * An object drawn as an outline around the objects it lists.
 *
 * @typedef {Object} Hull
 * @property {string} id The id of the object.
 * @property {string} name The name to draw above the outline.
 * @property {string} color The color of the outline.
 * @property {boolean} flagged Whether to draw it in red with a thick border.
 * @property {number} padding The space between the listed objects and the outline.
 * @property {string[]} nodeIds The ids of the objects inside.
 * @property {string[]} linkedIds The ids of the objects at the other end of lines to this one.
 */

/**
 * The outline of a hull at one moment, from hullOutline, and the upright box that just holds it.
 *
 * It is worked out again for each use and never kept, as objects move.
 *
 * @typedef {Object} Outline
 * @property {number[][]} corners The corners, as [x, y] pairs in clockwise order on screen.
 * @property {number} left The lowest x of the corners.
 * @property {number} right The highest x of the corners.
 * @property {number} top The lowest y of the corners.
 * @property {number} bottom The highest y of the corners.
 */

const HULL_COLORS = ['#2457c5', '#1f7a3d', '#8a5a00', '#7a3db8', '#00798c', '#b8457a'];
const HULL_FLAG_COLOR = '#b3261e';
const HULL_PADDING = 30; // space between the listed objects and the outline
const HULL_STEP = 26; // extra space around a hull that shares objects with another, so both show
const HULL_GAP = 60; // least space between an outline and an object moved out of it

/**
 * Take the listing property off the objects drawn as hulls, so that the visualizer does not also draw a
 * line to everything they list. Their other references are still drawn.
 *
 * @param {Object[]} objects The STIX objects.
 * @param {HullKind[]} kinds Which objects are drawn as hulls.
 * @returns {Object[]} The objects to give to the visualizer. The originals are not changed.
 */
function withoutListed(objects, kinds) {
  return objects.map((o) => {
    const kind = kinds.find((k) => k.type === o.type);
    if (!kind) return o;
    const { [kind.property]: listed, ...rest } = o;
    return rest;
  });
}

/**
 * Make a hull for each object of the given kinds that lists an object in the diagram.
 *
 * A listed object that is a hull itself counts as what it lists, so its hull is inside. Listed
 * relationships do not stretch the outline: between two listed objects they are inside it anyway.
 * The node of a hull's own object is hidden, or, if lines lead to it, becomes a dot on the outline
 * where they end. Hidden edges from it hold the listed objects together while the graph is laid out.
 *
 * @param {Object[]} objects The STIX objects, with their listing properties.
 * @param {HullKind[]} kinds Which objects to draw as hulls.
 * @param {vis.DataSet} nodes The visualizer's nodes; those of the hulls' own objects are changed.
 * @param {vis.DataSet} edges The visualizer's edges; the hidden edges are added.
 * @param {Set<string>} flagged The ids of the objects to draw in red.
 * @returns {Hull[]} The hulls, smallest first.
 */
function makeHulls(objects, kinds, nodes, edges, flagged) {
  // which objects become hulls: those of a chosen type that list something in the diagram
  const listing = new Map(); // id of an object to draw as a hull -> the ids it lists
  for (const o of objects) {
    const kind = kinds.find((k) => k.type === o.type);
    const refs = kind ? [].concat(o[kind.property] || []) : [];
    if (refs.some((ref) => ref !== o.id && nodes.get(ref))) listing.set(o.id, refs);
  }
  /**
   * Add the objects that one object lists to nodeIds. A listed hull adds what it lists, not itself.
   *
   * @param {string} id The id of the object whose list to read.
   * @param {Set<string>} nodeIds The ids found so far; added to.
   * @param {Set<string>} seen The ids of the hulls read so far; added to.
   */
  const collect = (id, nodeIds, seen) => {
    if (seen.has(id)) return; // objects can list each other
    seen.add(id);
    for (const ref of listing.get(id)) {
      if (listing.has(ref)) collect(ref, nodeIds, seen);
      else if (nodes.get(ref)) nodeIds.add(ref);
    }
  };
  const found = [];
  for (const id of listing.keys()) {
    const [nodeIds, seen] = [new Set(), new Set()];
    collect(id, nodeIds, seen);
    if (nodeIds.size) found.push({ id, nodeIds: [...nodeIds], hullCount: seen.size });
  }
  // a hull comes after the hulls inside it, and is wider than those it shares objects with
  found.sort((a, b) => a.nodeIds.length - b.nodeIds.length || a.hullCount - b.hullCount);
  const levels = new Map(); // node id -> how many levels of hulls are around it so far
  // a node shared by several hulls takes each one a level further out, so their outlines are apart
  const hulls = found.map(({ id, nodeIds }, i) => {
    const level = Math.max(...nodeIds.map((n) => levels.get(n) || 0));
    nodeIds.forEach((n) => levels.set(n, level + 1));
    // lines with this object at exactly one end, so not a line from the object to itself
    const links = edges.get({ filter: (e) => (e.from === id) !== (e.to === id) });
    return {
      id,
      name: nodes.get(id).label,
      color: flagged.has(id) ? HULL_FLAG_COLOR : HULL_COLORS[i % HULL_COLORS.length],
      flagged: flagged.has(id),
      padding: HULL_PADDING + HULL_STEP * level,
      nodeIds,
      linkedIds: links.map((e) => (e.from === id ? e.to : e.from)),
    };
  });
  // replace each hull's own node, now that the names and lines have been read from it
  for (const hull of hulls) {
    nodes.update(hull.linkedIds.length
      ? { id: hull.id, shape: 'dot', size: 8, label: ' ', borderWidth: 1, color: { background: hull.color, border: hull.color } }
      : { id: hull.id, hidden: true });
    edges.add(hull.nodeIds.map((id) => ({ from: hull.id, to: id, hidden: true })));
  }
  return hulls;
}

// Measures labels in the visualizer's font, for nodeBox: label -> width.
const labelWidths = new Map();
const labelRuler = document.createElement('canvas').getContext('2d');
labelRuler.font = '20px arial';

/**
 * Get the box that an icon and the label under it take up on the canvas.
 *
 * vis-network's getBoundingBox is wrong for nodes outside the visible part of the canvas, so this
 * measures the label itself. The widths are kept in labelWidths, as this runs for every node each time
 * the graph is drawn.
 *
 * @param {vis.Network} graph The vis-network graph the hulls are drawn on.
 * @param {vis.DataSet} nodes The nodes of the graph.
 * @param {string} id The id of the node.
 * @returns {{left: number, right: number, top: number, bottom: number}} The box, in canvas coordinates.
 */
function nodeBox(graph, nodes, id) {
  const { label = '' } = nodes.get(id);
  if (!labelWidths.has(label)) labelWidths.set(label, labelRuler.measureText(label).width);
  const half = Math.max(30, labelWidths.get(label) / 2);
  const { x, y } = graph.getPosition(id);
  return { left: x - half, right: x + half, top: y - 30, bottom: y + 60 };
}

/**
 * Find the smallest convex polygon around points: the shape a rubber band around them would make.
 *
 * This is Andrew's monotone chain algorithm: sort the points, then walk along them twice, once for the
 * top edge and once for the bottom edge.
 *
 * @param {number[][]} points The points, as [x, y] pairs.
 * @returns {number[][]} The corners of the polygon, as [x, y] pairs in clockwise order on screen.
 */
function convexHull(points) {
  // left to right; points with the same x from top to bottom
  const sorted = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  /**
   * Trace one edge of the polygon.
   *
   * @param {number[][]} list All the points, in order from one end of the edge to the other.
   * @returns {number[][]} The corners along the edge, without the last, where the other edge starts.
   */
  const half = (list) => {
    const out = [];
    for (const p of list) {
      // before adding p, drop earlier corners that p shows are not on the outside
      while (out.length > 1) {
        const [a, b] = out.slice(-2);
        // cross product of a->b and a->p: which way the path a -> b -> p turns at b. Canvas y points
        // down, so positive is clockwise on screen. This means b sticks out, so it stays.
        // Zero is a straight line and negative a dent, so b goes, and the loop tests the corner before it.
        if ((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) > 0) break;
        out.pop();
      }
      out.push(p);
    }
    // the last point is where the other pass starts, so leave it out here
    return out.slice(0, -1);
  };
  // left to right gives the top edge, right to left the bottom edge. Both passes turn clockwise, so
  // joined end to end they go once around the shape.
  return [...half(sorted), ...half(sorted.reverse())];
}

/**
 * Work out the outline of a hull at its objects' present positions, with rounded corners.
 *
 * @param {vis.Network} graph The vis-network graph the hulls are drawn on.
 * @param {vis.DataSet} nodes The nodes of the graph.
 * @param {Hull} hull The hull.
 * @returns {Outline} The outline and its box.
 */
function hullOutline(graph, nodes, hull) {
  const points = [];
  // each listed object adds the four corners of its box
  for (const box of hull.nodeIds.map((id) => nodeBox(graph, nodes, id))) {
    for (const [x, y] of [[box.left, box.top], [box.right, box.top], [box.right, box.bottom], [box.left, box.bottom]]) {
      // not the corner itself but 16 points on a circle around it, 22.5 degrees apart: the circle's
      // radius is the space around the object, and its curve rounds the outline's corners
      for (let i = 0; i < 16; i++) {
        points.push([x + hull.padding * Math.cos((i * Math.PI) / 8), y + hull.padding * Math.sin((i * Math.PI) / 8)]);
      }
    }
  }
  // most of these points are inside the shape; keep the ones on the outside
  const corners = convexHull(points);
  const xs = corners.map((p) => p[0]);
  const ys = corners.map((p) => p[1]);
  return { corners, left: Math.min(...xs), right: Math.max(...xs), top: Math.min(...ys), bottom: Math.max(...ys) };
}

/**
 * Check whether a point is inside an outline.
 *
 * @param {Outline} outline The outline of a hull, from hullOutline.
 * @param {number} x The x of the point.
 * @param {number} y The y of the point.
 * @returns {boolean} True if the point is inside the outline or on it.
 */
function insideHull(outline, x, y) {
  // quick answer for most points: outside the box means outside the outline
  if (x < outline.left || x > outline.right || y < outline.top || y > outline.bottom) return false;
  // in the box, but maybe outside a slanted side: walk around the outline, one side (a to b) at a time
  const { corners } = outline;
  return corners.every(([ax, ay], i) => {
    const [bx, by] = corners[(i + 1) % corners.length];
    // the cross product from convexHull: the corners go clockwise, so a point inside is on the
    // clockwise side of every side, or on it
    return (bx - ax) * (y - ay) - (by - ay) * (x - ax) >= 0;
  });
}

/**
 * Find the point of an outline that is nearest to another point.
 *
 * @param {Outline} outline The outline of a hull, from hullOutline.
 * @param {{x: number, y: number}} point The point to measure from.
 * @returns {{x: number, y: number, distance: number}} The nearest point, and how far away it is.
 */
function nearestOnOutline({ corners }, { x, y }) {
  let best = null;
  // find the nearest point on each side (a to b), and keep the best
  corners.forEach(([ax, ay], i) => {
    const [bx, by] = corners[(i + 1) % corners.length];
    // how far along the side the point is level with: 0 is at a, 1 is at b (|| 1: a side of no length)
    const along = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2 || 1);
    // beyond either end, the nearest point is that end
    const t = Math.min(1, Math.max(0, along));
    const point = { x: ax + t * (bx - ax), y: ay + t * (by - ay) };
    const distance = Math.hypot(point.x - x, point.y - y);
    if (!best || distance < best.distance) best = { ...point, distance };
  });
  return best;
}

/**
 * Keep a hull's dot on its outline, nearest to where the lines to it come from.
 *
 * Moving the dot draws the graph again, so it only moves when it is out of place. A hull that no lines
 * lead to has no dot.
 *
 * @param {vis.Network} graph The vis-network graph the hulls are drawn on.
 * @param {Hull} hull The hull.
 * @param {Outline} outline The outline of a hull, from hullOutline.
 */
function placeDot(graph, hull, outline) {
  if (!hull.linkedIds.length) return;
  const at = hull.linkedIds.map((id) => graph.getPosition(id));
  // the average position of the objects the lines come from
  const middle = { x: at.reduce((sum, p) => sum + p.x, 0) / at.length, y: at.reduce((sum, p) => sum + p.y, 0) / at.length };
  const target = nearestOnOutline(outline, middle);
  const now = graph.getPosition(hull.id);
  if (Math.hypot(target.x - now.x, target.y - now.y) > 1) graph.moveNode(hull.id, target.x, target.y);
}

/**
 * Draw the hulls behind everything already on the canvas, so this runs after the graph is drawn.
 *
 * @param {CanvasRenderingContext2D} ctx The canvas of the graph.
 * @param {vis.Network} graph The vis-network graph the hulls are drawn on.
 * @param {vis.DataSet} nodes The nodes of the graph.
 * @param {Hull[]} hulls The hulls from makeHulls.
 */
function paintHulls(ctx, graph, nodes, hulls) {
  ctx.save();
  // new drawing goes behind what is there, so what is drawn first ends up in front: the names, then the
  // hulls from smallest to largest
  ctx.globalCompositeOperation = 'destination-over';
  ctx.setLineDash([]);
  const outlines = hulls.map((hull) => hullOutline(graph, nodes, hull));
  ctx.font = 'bold 22px system-ui, sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'bottom';
  // each name goes just above the highest point of its outline
  hulls.forEach((hull, i) => {
    const top = outlines[i].corners.reduce((best, p) => (p[1] < best[1] ? p : best));
    ctx.fillStyle = hull.color;
    ctx.fillText(hull.name, top[0], top[1] - 3);
  });
  // join the corners with straight lines, then draw the border and a see-through fill
  hulls.forEach((hull, i) => {
    ctx.beginPath();
    outlines[i].corners.forEach(([x, y]) => ctx.lineTo(x, y));
    ctx.closePath();
    ctx.strokeStyle = hull.color;
    ctx.lineWidth = hull.flagged ? 6 : 2;
    ctx.stroke();
    ctx.globalAlpha = 0.1;
    ctx.fillStyle = hull.color;
    ctx.fill();
    ctx.globalAlpha = 1;
  });
  ctx.restore();
  // after restore, as moving a dot makes vis-network draw again
  hulls.forEach((hull, i) => placeDot(graph, hull, outlines[i]));
}

/**
 * Move objects that are not listed out of a hull, so that being inside means being listed.
 *
 * Moving one can change another hull, so this repeats until nothing moves, within a limit, as
 * overlapping hulls cannot always be told apart this way. It runs once, after the layout; objects the
 * user drags later stay where they are put.
 *
 * @param {vis.Network} graph The vis-network graph the hulls are drawn on.
 * @param {vis.DataSet} nodes The nodes of the graph.
 * @param {Hull[]} hulls The hulls from makeHulls.
 * @returns {boolean} True if no hull has an object inside that it does not list.
 */
function clearHulls(graph, nodes, hulls) {
  const hullIds = new Set(hulls.map((hull) => hull.id));
  // the objects drawn as icons; a hull's own node is hidden or a dot
  const visible = nodes.getIds().filter((id) => !hullIds.has(id));
  for (let round = 0; round < 20; round++) {
    let moved = false;
    for (const hull of hulls) {
      const outline = hullOutline(graph, nodes, hull);
      const listed = new Set(hull.nodeIds);
      // the average of the outline's corners, as [x, y]
      const middle = [0, 1].map((k) => outline.corners.reduce((sum, p) => sum + p[k], 0) / outline.corners.length);
      /**
       * Check whether any part of a box is inside the outline, at points closer together than a hull is wide.
       *
       * @param {Object} box The box, from nodeBox.
       * @param {number} dx How far to the right to move the box first.
       * @param {number} dy How far down to move the box first.
       * @returns {boolean} True if any of the points is inside.
       */
      const inside = (box, dx, dy) => {
        for (let x = box.left; x < box.right + 30; x += 30) {
          for (const y of [box.top, (box.top + box.bottom) / 2, box.bottom]) {
            if (insideHull(outline, Math.min(x, box.right) + dx, y + dy)) return true;
          }
        }
        return false;
      };
      for (const id of visible) {
        const box = nodeBox(graph, nodes, id);
        if (listed.has(id) || !inside(box, 0, 0)) continue;
        const start = graph.getPosition(id);
        const others = visible.filter((other) => other !== id).map((other) => graph.getPosition(other));
        // step straight away from the middle until clear of the outline and not on top of another object
        const angle = Math.atan2(start.y - middle[1], start.x - middle[0]);
        let { x, y } = start;
        while (inside(box, x - start.x, y - start.y) || nearestOnOutline(outline, { x, y }).distance < HULL_GAP
          || others.some((at) => Math.hypot(at.x - x, at.y - y) < 2 * HULL_GAP)) {
          x += 20 * Math.cos(angle);
          y += 20 * Math.sin(angle);
        }
        graph.moveNode(id, x, y);
        moved = true;
      }
    }
    if (!moved) return true;
  }
  return false;
}

/**
 * Zoom and center the graph so that all objects, outlines and their names are in view.
 *
 * @param {vis.Network} graph The vis-network graph the hulls are drawn on.
 * @param {vis.DataSet} nodes The nodes of the graph.
 * @param {Hull[]} hulls The hulls from makeHulls.
 * @param {HTMLElement} box The page element the graph is drawn in.
 */
function fitHulls(graph, nodes, hulls, box) {
  const hidden = new Set(hulls.map((hull) => hull.id));
  const points = hulls.flatMap((hull) => hullOutline(graph, nodes, hull).corners).map(([x, y]) => [x, y - 30]); // the name
  for (const hull of hulls) points.push(...hullOutline(graph, nodes, hull).corners);
  // the objects' boxes, as some are outside every hull
  for (const id of nodes.getIds().filter((i) => !hidden.has(i))) {
    const b = nodeBox(graph, nodes, id);
    points.push([b.left, b.top], [b.right, b.bottom]);
  }
  /**
   * Find the lowest and highest coordinate of the points.
   *
   * @param {number} k 0 for x, 1 for y.
   * @returns {number[]} The lowest and the highest.
   */
  const range = (k) => [Math.min(...points.map((p) => p[k])), Math.max(...points.map((p) => p[k]))];
  const [[left, right], [top, bottom]] = [range(0), range(1)];
  graph.moveTo({
    position: { x: (left + right) / 2, y: (top + bottom) / 2 },
    // the largest zoom at which everything fits, with a small margin, but never larger than life
    scale: Math.min(1, (0.96 * box.clientWidth) / (right - left), (0.96 * box.clientHeight) / (bottom - top)),
  });
}

/**
 * Let the user drag a hull by any empty place inside it, or by its dot.
 *
 * The objects it lists move, and the outline follows them. Where hulls overlap, the one with the fewest
 * objects is dragged, as for a click. vis-network would move the whole view instead, so that is
 * switched off during the drag.
 *
 * @param {vis.Network} graph The vis-network graph the hulls are drawn on.
 * @param {vis.DataSet} nodes The nodes of the graph.
 * @param {Hull[]} hulls The hulls from makeHulls.
 * @param {HTMLElement} box The page element the graph is drawn in.
 */
function dragHulls(graph, nodes, hulls, box) {
  graph.on('dragStart', ({ nodes: [nodeId], pointer, event }) => {
    if (event.srcEvent.shiftKey) return; // vis-network draws a selection box
    const id = nodeId === undefined ? hullAt(graph, nodes, hulls, pointer.canvas) : nodeId;
    const hull = hulls.find((h) => h.id === id);
    if (!hull) return; // an object, or outside every hull
    // where everything was when the drag began; each move is measured from there
    const start = graph.getPositions(hull.nodeIds);
    /**
     * Move the listed objects as far as the mouse has moved since the drag began.
     *
     * @param {PointerEvent} e The mouse movement.
     */
    const move = (e) => {
      // the mouse position in the graph's own coordinates, which zooming and panning change
      const frame = box.getBoundingClientRect();
      const now = graph.DOMtoCanvas({ x: e.clientX - frame.left - box.clientLeft, y: e.clientY - frame.top - box.clientTop });
      for (const [listed, at] of Object.entries(start)) {
        graph.moveNode(listed, at.x + now.x - pointer.canvas.x, at.y + now.y - pointer.canvas.y);
      }
    };
    /**
     * End the drag, and let vis-network move the view again.
     */
    const stop = () => {
      window.removeEventListener('pointermove', move);
      graph.setOptions({ interaction: { dragView: true } });
    };
    graph.setOptions({ interaction: { dragView: false } });
    window.addEventListener('pointermove', move);
    // on window, so that the drag also ends when the mouse is let go outside the diagram
    for (const end of ['pointerup', 'pointercancel']) window.addEventListener(end, stop, { once: true });
  });
}

/**
 * Show hulls in a graph view, keep them around their objects as these move, and let the user drag them.
 *
 * @param {GraphView} view The visualizer's view, from makeGraphView.
 * @param {Hull[]} hulls The hulls from makeHulls.
 * @param {HTMLElement} box The page element the graph is drawn in.
 * @param {function(): void} onMixed Called if an object ended up inside a hull that does not list it.
 */
function showHulls(view, hulls, box, onMixed) {
  const graph = view.graph;
  const nodes = view.nodeDataSet;
  dragHulls(graph, nodes, hulls, box);
  graph.on('afterDrawing', (ctx) => paintHulls(ctx, graph, nodes, hulls));
  graph.once('stabilized', () => {
    // the layout has settled
    if (!clearHulls(graph, nodes, hulls)) onMixed();
    fitHulls(graph, nodes, hulls, box);
  });
}

/**
 * Find the object whose hull is at a point. Where hulls overlap, it is the one with the fewest objects.
 *
 * @param {vis.Network} graph The vis-network graph the hulls are drawn on.
 * @param {vis.DataSet} nodes The nodes of the graph.
 * @param {Hull[]} hulls The hulls from makeHulls.
 * @param {{x: number, y: number}} point The point, in canvas coordinates.
 * @returns {string|undefined} The id of the object, or undefined if no hull is there.
 */
function hullAt(graph, nodes, hulls, point) {
  const hits = hulls.filter((hull) => insideHull(hullOutline(graph, nodes, hull), point.x, point.y));
  hits.sort((a, b) => a.nodeIds.length - b.nodeIds.length);
  return hits.length ? hits[0].id : undefined;
}
