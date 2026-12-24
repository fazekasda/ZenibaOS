// SPDX-License-Identifier: Apache-2.0
//
// The phone page of the Model Citizens CTF. docs/ctf-page.md describes it.
// Text reaches the page only as text nodes, never as HTML. Nothing is
// requested or stored after the page has loaded. The badge's own copy also has
// badge.js, which does both and replaces the start view.
"use strict";

(function () {
  const NAMES = { lease: "Lease Lost", cache: "Yesterday's Address", route: "Wrong Platform" };
  const ABOUT = {
    lease: "Two phones join a network at once. Find the four messages of one of them.",
    cache: "An address changes twice. Find out which one a phone uses, and when.",
    route: "Three routes and a default route overlap. Find the desk for each parcel."
  };
  const BUTTONS = { U: "UP", D: "DOWN", A: "A", B: "B" };
  const FRAGMENT = /^#(lease|cache|route)\.([0-9a-f]{8})$/;

  const view = document.getElementById("view");
  let shown = null;
  let resting = 0;

  function el(tag, attributes) {
    const node = document.createElement(tag);
    Object.keys(attributes || {}).forEach(function (name) { node.setAttribute(name, attributes[name]); });
    for (let i = 2; i < arguments.length; i++) node.append(arguments[i]);
    return node;
  }

  // An address that is wider than the page breaks after a dot or a colon.
  function fill(node, text) {
    node.textContent = "";
    text.split(/([.:])/).forEach(function (part, i) { node.append(part, i % 2 ? el("wbr") : ""); });
    return node;
  }

  function data(text) {
    return fill(el("span", { class: "data" }), text);
  }

  function button(text, style, act) {
    const node = el("button", { type: "button", class: style }, text);
    node.addEventListener("click", act);
    return node;
  }

  // Browsers fill in the inputs of a page that was left. Chrome sends no event
  // for that, but autocomplete="off" stops it. Firefox ignores that for radio
  // buttons when it restores a session, and sends "input" without "change". A
  // choice by the player sends both, "input" first.
  function radio(name, act) {
    const node = el("input", { type: "radio", name: name, autocomplete: "off" });
    node.addEventListener("input", act);
    return node;
  }

  // The second tap of a double tap must not land in what the first one opened.
  // Nobody has read that yet, so half a second is not missed.
  function rest() {
    clearTimeout(resting);
    view.className = "rest";
    resting = setTimeout(function () { view.className = ""; }, 500);
  }

  function clock(minute) {
    return String(Math.floor(minute / 60)).padStart(2, "0") + ":" + String(minute % 60).padStart(2, "0");
  }

  // Each round gets its facts and a function to call when a choice changes.
  // It returns its nodes, those to lock once it is solved, the answer so far,
  // with null for an open choice, and what to say while one is open.

  function lease(facts, changed) {
    const name = facts.phone.name;
    const words = { DISCOVER: "from", OFFER: "offers", REQUEST: "wants", ACK: "leases" };
    const picked = [];
    const places = [];
    const cards = facts.cards.map(function (card, n) {
      places.push(el("span", { class: "place" }));
      return button(el("span", {},
        el("b", {}, card.type + " "),
        data("xid " + card.xid + " "),
        data(words[card.type] + " " + (card.mac || card.ip) + " ")
      ), "card", function () {
        const at = picked.indexOf(n);
        if (at >= 0) picked.splice(at, 1);
        else if (picked.length < 4) picked.push(n);
        else return changed("Four cards are chosen. Tap one of them to take it back.");
        update();
      });
    });
    function update() {
      cards.forEach(function (card, n) {
        const at = picked.indexOf(n);
        card.setAttribute("aria-pressed", String(at >= 0));
        places[n].textContent = at < 0 ? "" : ["1st", "2nd", "3rd", "4th"][at];
      });
      changed("");
    }
    cards.forEach(function (card, n) { card.append(places[n]); });
    update();
    const group = el("div", { class: "cards", role: "group", "aria-label": "The eight cards" });
    group.append.apply(group, cards);
    const clear = button("Take all cards back", "plain", function () {
      picked.length = 0;
      update();
    });
    return {
      nodes: [
        el("p", {}, name + "'s phone carries the missing parcel. Its MAC: ", data(facts.phone.mac)),
        el("p", {}, facts.other.name + "'s phone joins too. Each join keeps one xid, its transaction ID."),
        el("p", {}, el("strong", {}, "Pick the four cards of " + name + "'s phone in the order they were sent."),
          " Tap a chosen card to take it back."),
        group,
        clear
      ],
      locks: cards.concat(clear),
      answer: function () { return [0, 1, 2, 3].map(function (i) { return i < picked.length ? picked[i] : null; }); },
      open: "Choose four cards first."
    };
  }

  function cache(facts, changed) {
    const start = facts.cached.at;
    const picked = [null, null, null];
    const locks = [];
    const events = [{
      at: start,
      node: el("p", {}, clock(start) + " phone asks and gets ", data(facts.cached.address), " with TTL " + facts.ttl + " min")
    }];
    facts.changes.forEach(function (change) {
      events.push({ at: change.at, node: el("p", {}, clock(change.at) + " record changes to ", data(change.address)) });
    });
    facts.parcels.forEach(function (parcel, i) {
      const age = el("p", { class: "small" });
      const group = el("fieldset", {}, el("legend", {}, clock(parcel.at) + " " + parcel.name + " is delivered"), age);
      facts.options.forEach(function (address, n) {
        const choice = radio("delivery" + i, function () {
          picked[i] = n;
          changed("");
        });
        locks.push(choice);
        group.append(el("label", { class: "choice" }, choice, data(address)));
      });
      events.push({ at: parcel.at, node: group, age: age });
    });
    events.sort(function (a, b) { return a.at - b.at; });
    const end = events[events.length - 1].at + 5;

    const list = el("ol", { class: "events" });
    events.forEach(function (event) {
      event.row = el("li", {}, event.node);
      if (!event.age) {
        event.age = el("p", { class: "small" });
        event.row.append(event.age);
      }
      list.append(event.row);
    });

    // The upper lane is the record, split where it changes. The marks below
    // it are the deliveries.
    const lanes = el("div", { class: "lanes", "aria-hidden": "true" });
    function lane(style, from, to) {
      const node = el("i", { class: style });
      node.style.left = 100 * (from - start) / (end - start) + "%";
      if (to) node.style.width = 100 * (to - from) / (end - start) + "%";
      lanes.append(node);
      return node;
    }
    lane("part", start, facts.changes[0].at);
    lane("part", facts.changes[0].at, facts.changes[1].at);
    lane("part", facts.changes[1].at, end);
    facts.parcels.forEach(function (parcel) { lane("stop", parcel.at); });
    const hand = lane("hand", start);

    const time = el("span", { class: "clock" });
    const says = data("");
    const slider = el("input", { type: "range", id: "time", autocomplete: "off", min: start, max: end, step: 1, value: start });
    function move(minute) {
      const address = Rounds.record(facts, minute);
      slider.value = minute;
      slider.setAttribute("aria-valuetext", clock(minute) + ", the record says " + address);
      time.textContent = clock(minute);
      fill(says, address);
      hand.style.left = 100 * (minute - start) / (end - start) + "%";
      events.forEach(function (event) {
        const age = minute - event.at;
        event.age.textContent = age < 0 ? "in " + -age + " min" : age ? age + " min ago" : "now";
        event.row.className = age < 0 ? "" : "past";
      });
    }
    slider.addEventListener("input", function () { move(Number(slider.value)); });
    function jump(step) {
      return function () {
        const now = Number(slider.value);
        const times = events.map(function (event) { return event.at; }).filter(function (at) {
          return step < 0 ? at < now : at > now;
        });
        if (times.length) move(step < 0 ? times[times.length - 1] : times[0]);
      };
    }
    move(start);
    return {
      nodes: [
        el("p", {}, el("strong", {}, "Which " + facts.name + " address does the phone use for each delivery?")),
        el("ul", {},
          el("li", {}, "After " + clock(start) + " the phone asks only when a parcel is delivered."),
          el("li", {}, "It keeps an answer until its age is the TTL, to the minute, and does not ask before."),
          el("li", {}, "From that minute the next delivery asks again. The phone keeps the new answer for a full TTL."),
          el("li", {}, "The answer is what the record says at the minute of asking. A change counts from its minute.")),
        el("div", { class: "timeline" },
          el("p", {}, time, "The record says ", says),
          lanes,
          el("label", { for: "time" }, "Move the time"),
          slider,
          el("div", { class: "pair" },
            button("Previous event", "plain", jump(-1)), button("Next event", "plain", jump(1))),
          el("p", { class: "small" }, "Upper bar: the record, split where it changes. Marks below it: the deliveries.")),
        list
      ],
      locks: locks,
      answer: function () { return picked.slice(); },
      open: "Choose an address for every delivery first."
    };
  }

  // The bits of two addresses, one above the other, with the first `length`
  // marked. Each of the four parts has 8 bits, and large text wraps between them.
  function ruler(address, network, length) {
    return [0, 8, 16, 24].map(function (from) {
      const part = el("span", {});
      [address, network].forEach(function (value) {
        const bits = value.toString(2).padStart(32, "0").slice(from, from + 8);
        const marked = Math.max(0, length - from);
        part.append(el("span", {}, el("b", {}, bits.slice(0, marked)), bits.slice(marked)));
      });
      return part;
    });
  }

  function route(facts, changed) {
    const picked = [null, null, null];
    let current = 0;
    const question = el("legend", {});
    const desks = el("fieldset", {}, question);
    const rulers = [];
    const choices = facts.routes.map(function (item, n) {
      const range = Rounds.prefix(item.prefix);
      const choice = radio("desk", function () {
        picked[current] = n;
        update();
        changed("");
      });
      rulers.push(el("span", { class: "bits", "aria-hidden": "true" }));
      desks.append(el("label", { class: "choice route" },
        el("span", { class: "name" }, choice, el("span", {}, item.desk + ", metric " + item.metric + " ")),
        range.length ? "" : "Default route ",
        data(item.prefix + " "),
        data("up to " + Rounds.dotted(range.last) + " "),
        rulers[n]));
      return choice;
    });
    const chosen = [];
    const tabs = facts.parcels.map(function (parcel, i) {
      chosen.push(el("small", {}));
      return radio("parcel", function () {
        current = i;
        update();
      });
    });
    const parcels = el("fieldset", {}, el("legend", {}, "Choose a parcel"));
    const row = el("div", { class: "parcels" });
    tabs.forEach(function (tab, i) {
      row.append(el("label", { class: "choice" }, tab, el("span", {}, facts.parcels[i].name + " "), chosen[i]));
    });
    parcels.append(row);
    // The class does the work of :checked, which WebKit does not always draw
    // again when a script changes a locked radio button.
    function show(input, on) {
      input.checked = on;
      input.nextSibling.className = on ? "chosen" : "";
    }
    function update() {
      const parcel = facts.parcels[current];
      const address = Rounds.prefix(parcel.address + "/32").value;
      tabs.forEach(function (tab, i) { show(tab, i === current); });
      question.textContent = "";
      question.append(parcel.name + " to ", data(parcel.address));
      choices.forEach(function (choice, n) {
        const range = Rounds.prefix(facts.routes[n].prefix);
        show(choice, picked[current] === n);
        rulers[n].textContent = "";
        rulers[n].append.apply(rulers[n], ruler(address, range.value, range.length));
      });
      chosen.forEach(function (node, i) {
        node.textContent = picked[i] === null ? "no desk yet" : facts.routes[picked[i]].desk;
      });
    }
    update();
    return {
      nodes: [
        el("p", {}, el("strong", {}, "A router sends each parcel to one desk. Which one?"), " A lower metric is cheaper."),
        el("p", {}, "The ruler of a route shows the bits of the parcel's address above those of the route. " +
          "The marked bits are the prefix. A route fits if they are the same in both rows."),
        parcels,
        desks,
        button("Next parcel", "plain", function () {
          current = (current + 1) % 3;
          update();
          tabs[current].focus();
        })
      ],
      locks: choices,
      answer: function () { return picked.slice(); },
      open: "Choose a desk for every parcel first."
    };
  }

  const PLAY = { lease: lease, cache: cache, route: route };

  function startPractice(id) {
    const seed = Math.floor(Math.random() * 0x100000000);
    // The mark stays with this entry of the history, also after a reload.
    history.pushState({ practice: true }, "", "#" + id + "." + Rounds.hex(seed, 8));
    show();
  }

  function solved(id, seed, answer, practice) {
    const keys = el("ol", { class: "code" });
    Rounds.code(id, seed, answer).split("").forEach(function (key) {
      keys.append(el("li", {}, el("b", { "aria-hidden": "true" }, key), BUTTONS[key]));
    });
    const heading = el("h2", { tabindex: "-1" }, "Your code");
    const node = el("section", {}, heading, keys);
    if (practice) {
      node.append(el("p", {}, "This was a practice round, so no badge waits for this code. In a round from a badge " +
        "you would now press these six buttons on it, from left to right, row by row."));
    } else {
      node.append(el("p", {}, "Ask the person who wears the badge to open the answer view of this round. Then press these " +
        "six buttons on it, from left to right, row by row. The code counts only on the badge that gave you this round."));
    }
    node.append(el("h2", {}, "What this round shows"), el("p", {}, Rounds.LESSONS[id]),
      button("Practice " + NAMES[id], "plain", function () { startPractice(id); }));
    return { node: node, heading: heading };
  }

  const badge = window.Badge && window.Badge({ el: el, button: button, rest: rest, NAMES: NAMES, ABOUT: ABOUT });

  function roundView(id, seed, practice) {
    let tries = 0;
    const status = el("p", { role: "status" });
    const round = PLAY[id](Rounds.make(id, seed), function (text) { status.textContent = text; });
    const play = el("div", {});
    play.append.apply(play, round.nodes);
    const check = button("Check the answer", "", function () {
      const answer = round.answer();
      if (answer.indexOf(null) >= 0) {
        status.textContent = round.open;
      } else if (!Rounds.check(id, seed, answer)) {
        tries++;
        status.textContent = "Try " + tries + " is not right. Look at the facts again, change your answer and check once more.";
      } else {
        const code = function () { return solved(id, seed, answer, practice); };
        const result = badge && !practice ? badge.solved(id, seed, answer, code) : code();
        round.locks.forEach(function (node) { node.disabled = true; });
        check.hidden = true;
        status.textContent = badge && !practice ? "Right." : "Right. The code follows.";
        status.after(result.node);
        rest();
        result.heading.focus();
      }
    });
    return [
      el("h1", { tabindex: "-1" }, NAMES[id]),
      el("p", { class: "small" }, (practice ? "Practice round " : "Round ") + id + " " + Rounds.hex(seed, 8)),
      play,
      check,
      status,
      el("details", {}, el("summary", {}, "Hint"), el("p", {}, Rounds.HINTS[id])),
      el("a", { class: "link", href: "#" }, "All rounds")
    ];
  }

  function startView(malformed) {
    const nodes = [
      el("h1", { tabindex: "-1" }, "Find the missing parcel"),
      el("p", {}, "A parcel has disappeared between citizen service desks. Each round is a small puzzle about how " +
        "a network works and restores one part of the parcel's journey.")
    ];
    if (malformed) {
      nodes.push(el("p", { class: "note" }, el("strong", {}, "This address does not name a round."),
        " Open the address or the code that the badge shows once more, or practice here."));
    }
    nodes.push(
      el("p", {}, "To play for points, open the round that a badge shows you. A solved round gives you six button " +
        "presses for the badge."),
      el("h2", {}, "Practice without a badge"));
    Rounds.IDS.forEach(function (id) {
      nodes.push(el("p", {}, el("strong", {}, NAMES[id] + "."), " " + ABOUT[id]),
        button("Practice " + NAMES[id], "", function () { startPractice(id); }));
    });
    return nodes;
  }

  // Both events of a changed fragment lead here, so an unchanged one is left.
  function show() {
    const match = FRAGMENT.exec(location.hash);
    // A live round is on the badge's own page only.
    const live = !match && badge ? badge.live(location.hash) : null;
    const practice = Boolean(match && history.state && history.state.practice);
    const key = location.hash + (practice ? " practice" : "");
    if (key === shown) return;
    const first = shown === null;
    shown = key;
    if (badge) badge.leave();
    const nodes = match ? roundView(match[1], parseInt(match[2], 16), practice)
      : live ? live.nodes : (badge ? badge.start : startView)(location.hash.length > 1);
    while (view.firstChild) view.removeChild(view.firstChild);
    view.append.apply(view, nodes);
    const name = match ? NAMES[match[1]] : live && live.name;
    document.title = (name ? name + " - " : "") + "Model Citizens CTF";
    if (!first) {
      rest();
      window.scrollTo(0, 0);
      nodes[0].focus();
    }
  }

  window.addEventListener("hashchange", show);
  window.addEventListener("popstate", show);
  show();
})();
