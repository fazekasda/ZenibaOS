// SPDX-License-Identifier: Apache-2.0
//
// The three phone rounds of the Model Citizens CTF, the same as
// apps/ctf/rounds.py. docs/ctf-rounds.md describes every draw and fact.
// The tests compare both, the texts too. No part of this touches the page.
"use strict";

var Rounds = (function () {
  const PHONES = ["Fern", "Juno", "Moss", "Pico", "Rune", "Sage", "Vega", "Wren"];
  const PARCELS = ["book", "clock", "kite", "lamp", "map", "radio", "scarf", "teapot"];
  const DESKS = ["Attic", "Bridge", "Cellar", "Garden", "Harbor", "Library", "Market", "Tower"];
  const STEPS = ["DISCOVER", "OFFER", "REQUEST", "ACK"];
  const NETS = ["192.0.2.", "198.51.100.", "203.0.113."];

  const HINTS = {
    lease: "A phone discovers, a server offers, the phone requests, the server acknowledges. " +
      "Only the discover card shows a MAC address. Its transaction ID, the xid, leads to the other three.",
    cache: "Take the deliveries in order. While the stored answer is younger than its TTL, the phone does not " +
      "look at the record. The first delivery after that stores what the record says at its minute, for another full TTL.",
    route: "Find every route whose range holds the address. The default route holds them all. " +
      "The narrowest range, which has the longest prefix, wins. The metric only decides between equal prefixes."
  };
  const LESSONS = {
    lease: "DHCP leases an address in four messages: discover, offer, request and acknowledgement. " +
      "The client picks a transaction ID, so phones that join at the same time can tell their replies apart.",
    cache: "A DNS answer may be reused until its TTL runs out. A correct change to the record therefore " +
      "appears late wherever the old answer is still stored. Lower the TTL well before a planned move.",
    route: "A router uses the most specific route that matches, the one with the longest prefix. " +
      "A default route matches everything with length 0, so it only gets what no other route wants, however cheap it is."
  };

  // Every value is an unsigned 32-bit integer. ">>> 0" keeps it one.
  function fnv(s) {
    let h = 0x811C9DC5;
    for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 0x01000193) >>> 0;
    return h;
  }

  function mix(z) {
    z = Math.imul(z ^ (z >>> 16), 0x21F0AAAD);
    z = Math.imul(z ^ (z >>> 15), 0x735A2D97);
    return (z ^ (z >>> 15)) >>> 0;
  }

  function hex(value, width) {
    return value.toString(16).padStart(width, "0");
  }

  function stream(id, seed) {
    let state = fnv(id + "." + hex(seed, 8));
    function next() {
      state = (state + 0x9E3779B9) >>> 0;
      return mix(state);
    }
    // The product is below 2^48, so it is exact.
    function below(n) {
      return Math.floor(next() * n / 0x100000000);
    }
    function other(n, taken) {
      const v = below(n - 1);
      return v >= taken ? v + 1 : v;
    }
    function shuffle(a) {
      for (let i = a.length - 1; i > 0; i--) {
        const j = below(i + 1);
        const kept = a[i];
        a[i] = a[j];
        a[j] = kept;
      }
      return a;
    }
    return { below: below, other: other, shuffle: shuffle };
  }

  function makeLease(r) {
    const names = r.shuffle(PHONES.slice());
    const m0 = r.below(256);
    const macs = [m0, r.other(256, m0)].map(function (m) { return "00:00:5e:00:53:" + hex(m, 2); });
    const h0 = r.below(65536);
    const l0 = r.below(65536);
    const h1 = r.below(65536);
    const l1 = r.other(65536, l0);
    const xids = [hex(h0, 4) + hex(l0, 4), hex(h1, 4) + hex(l1, 4)];
    const net = r.below(256);
    const a0 = r.below(190);
    const hosts = [a0, r.other(190, a0)];
    // Numbers 0 to 3 are the messages of the parcel's phone, 4 to 7 the others.
    const order = [0, 1, 2, 3, 4, 5, 6, 7];
    let at;
    do {
      r.shuffle(order);
      at = [0, 1, 2, 3].map(function (n) { return order.indexOf(n); });
    } while (at[0] < at[1] && at[1] < at[2] && at[2] < at[3]);
    return {
      phone: { name: names[0], mac: macs[0] },
      other: { name: names[1], mac: macs[1] },
      cards: order.map(function (n) {
        const who = n >> 2;
        const step = n & 3;
        const card = { type: STEPS[step], xid: xids[who] };
        if (step) card.ip = "192.168." + net + "." + (10 + hosts[who]);
        else card.mac = macs[who];
        return card;
      })
    };
  }

  function solveLease(facts) {
    const first = facts.cards.find(function (card) { return card.mac === facts.phone.mac; });
    return STEPS.map(function (step) {
      return facts.cards.findIndex(function (card) { return card.type === step && card.xid === first.xid; });
    });
  }

  // What the DNS record says at a minute. A change counts from its minute.
  function record(facts, minute) {
    let address = facts.cached.address;
    facts.changes.forEach(function (change) {
      if (change.at <= minute) address = change.address;
    });
    return address;
  }

  function makeCache(r) {
    const options = NETS.map(function (net) { return net + (1 + r.below(254)); });
    const role = r.shuffle([0, 1, 2]);
    const names = r.shuffle(PARCELS.slice());
    const start = 480 + 5 * r.below(85);
    const facts = { name: "desk.example", options: options, cached: { at: start, address: options[role[0]] } };
    for (;;) {
      facts.ttl = 20 + 5 * r.below(4);
      const first = start + 5 + 5 * r.below(14);
      const second = first + 5 + 5 * r.below(18);
      facts.changes = [
        { at: first, address: options[role[1]] },
        { at: second, address: options[role[2]] }
      ];
      facts.parcels = [];
      let slot = -1;
      for (let i = 0; i < 3; i++) {
        slot += 1 + r.below(13);
        facts.parcels.push({ name: names[i], at: start + 5 * slot + i + 1 });
      }
      const used = solveCache(facts).map(function (n) { return options[n]; });
      // Some delivery after the first expiry has to use an answer that was
      // stored again and is out of date.
      const late = facts.parcels.some(function (parcel, i) {
        return parcel.at - start >= facts.ttl && used[i] !== record(facts, parcel.at);
      });
      if (late && !(used[0] === used[1] && used[1] === used[2])) return facts;
    }
  }

  function solveCache(facts) {
    let since = facts.cached.at;
    let address = facts.cached.address;
    return facts.parcels.map(function (parcel) {
      if (parcel.at - since >= facts.ttl) {
        since = parcel.at;
        address = record(facts, since);
      }
      return facts.options.indexOf(address);
    });
  }

  function dotted(value) {
    return [value >>> 24, value >>> 16 & 255, value >>> 8 & 255, value & 255].join(".");
  }

  // The network address as an integer, the prefix length and the last address.
  // A shift by 32 does nothing in JavaScript, so length 0 is a case of its own.
  function prefix(text) {
    const parts = text.split("/");
    const length = Number(parts[1]);
    const value = parts[0].split(".").reduce(function (sum, part) { return sum * 256 + Number(part); }, 0);
    return { value: value, length: length, last: length ? (value | (0xFFFFFFFF >>> length)) >>> 0 : 0xFFFFFFFF };
  }

  function makeRoute(r) {
    const desks = r.shuffle(DESKS.slice());
    const names = r.shuffle(PARCELS.slice());
    // Level 0 is the default route. Each level lies inside the one before.
    const lengths = [0];
    lengths.push(12 + r.below(4));
    lengths.push(17 + r.below(6));
    lengths.push(24 + r.below(5));
    const high = r.below(65536);
    const base = (10 << 24 | high << 8 | r.below(256)) >>> 0;
    const metrics = [1 + r.below(9)].concat(r.shuffle([10, 20, 30]));
    function network(level) {
      const spare = 32 - lengths[level];
      return level ? (base >>> spare << spare) >>> 0 : 0;
    }
    const routes = r.shuffle([0, 1, 2, 3]).map(function (level, i) {
      return { prefix: dotted(network(level)) + "/" + lengths[level], desk: desks[i], metric: metrics[level] };
    });
    for (;;) {
      const levels = [];
      const parcels = [];
      for (let i = 0; i < 3; i++) {
        const level = r.below(4);
        let address = (network(3) | 1 + r.below((1 << 32 - lengths[3]) - 2)) >>> 0;
        if (level < 3) {
          // One changed bit leaves the next level but not this one.
          const from = Math.max(8, lengths[level]);
          address = (address ^ 1 << 31 - from - r.below(lengths[level + 1] - from)) >>> 0;
        }
        levels.push(level);
        parcels.push({ name: names[i], address: dotted(address) });
      }
      const top = Math.max.apply(null, levels);
      if (top > 1 && Math.min.apply(null, levels) < top &&
          new Set(parcels.map(function (parcel) { return parcel.address; })).size === 3) {
        return { routes: routes, parcels: parcels };
      }
    }
  }

  function solveRoute(facts) {
    const routes = facts.routes.map(function (route) { return prefix(route.prefix); });
    return facts.parcels.map(function (parcel) {
      const address = prefix(parcel.address + "/32").value;
      let best = -1;
      routes.forEach(function (route, n) {
        const fits = route.length === 0 || (address ^ route.value) >>> (32 - route.length) === 0;
        if (fits && (best < 0 || route.length > routes[best].length)) best = n;
      });
      return best;
    });
  }

  const MAKE = { lease: makeLease, cache: makeCache, route: makeRoute };
  const SOLVE = { lease: solveLease, cache: solveCache, route: solveRoute };

  // The callers pass a known ID and a seed from 0 to 2^32 - 1.
  function make(id, seed) {
    return MAKE[id](stream(id, seed));
  }

  function solve(id, facts) {
    return SOLVE[id](facts);
  }

  function code(id, seed, answer) {
    const h = mix(fnv("code." + id + "." + hex(seed, 8) + "." + answer.join("-")));
    return [0, 1, 2, 3, 4, 5].map(function (k) { return "UDAB"[h >>> 2 * k & 3]; }).join("");
  }

  // Compares the answers. Two answers can have the same code.
  function check(id, seed, answer) {
    const right = solve(id, make(id, seed));
    return answer.length === right.length && right.every(function (n, i) { return n === answer[i]; });
  }

  return {
    IDS: ["lease", "cache", "route"], HINTS: HINTS, LESSONS: LESSONS, hex: hex, make: make, solve: solve,
    code: code, check: check, record: record, prefix: prefix, dotted: dotted
  };
})();
