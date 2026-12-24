// SPDX-License-Identifier: Apache-2.0
//
// What the badge's own copy of the page adds to page.js: the nickname, the
// player's rounds, sending right answers, the leaderboard and a message to the
// wearer. docs/ctf-web.md describes the requests. Only badge.html loads this
// file. Everything that comes from the badge reaches the page as text and never
// as HTML.
"use strict";

window.Badge = function (page) {
  const el = page.el;
  const button = page.button;
  const PATIENCE = 15000; // The badge itself gives up after 10 seconds.
  const TRIES = 6; // Half a minute of pauses. Then the player decides.
  const MESSAGE = "/api/message";
  const NOTE_MAX = 280; // bytes in UTF-8, as the badge counts them
  const ANSWER_MAX = 256; // bytes of the request, BODY_MAX in web.py
  const CONTACT_MAX = 120;
  const MAYBE = " The message may have arrived already. Sending the same text again is safe.";
  const UNDELIVERED = {
    state: "Messages are paused at the moment. Your text is still here.",
    full: "The badge has no room for another message. Tell its wearer.",
    args: "The badge did not accept this text.",
    off: "This badge cannot take messages."
  };
  const REFUSED = {
    nick: "Use 1 to 16 letters, digits or signs, without accents or emoji.",
    taken: "Somebody plays with this nickname now. Take another one. If it is yours, the wearer of the badge can end the old game.",
    full: "All places are taken. Ask the wearer of the badge, or wait for a place.",
    state: "No new players at the moment.",
    ended: "This game was ended on the badge. Join again if you like.",
    sid: "This browser refuses the cookie that the game needs. Allow it, then join again."
  };

  // The rounds that are played on a laptop. The hints and lessons are those of
  // ranges.py, relay.py and zones.py on the badge.
  const LIVE_FRAGMENT = /^#(ranges|relay|zones)\.([0-9a-f]{8})$/;
  const LIVE = {
    ranges: {
      name: "Partial Delivery",
      about: "A manifest comes in parts and changes on the way. Collect one edition of it.",
      task: "The desk hands out your parcel's manifest of 16 lines only in parts, and it changes edition on the " +
        "way. Give the 16 marks at the ends of the lines, in order.",
      hint: "Ask for the manifest in parts with a Range header, at most 512 bytes each. Look at the ETag of every " +
        "reply: all your parts must share one. If-Match makes the desk tell you when it has changed.",
      lesson: "A range request fetches part of a resource. A strong ETag names one exact version of it. With " +
        "If-Match a client learns that the version changed and starts again instead of gluing two together.",
      address: function (seed) { return "http://192.168.4.1/ranges/" + seed; },
      commands: function (seed) {
        const url = "http://192.168.4.1/ranges/" + seed;
        return [
          ["macOS", "curl -i -H \"Range: bytes=0-511\" " + url],
          ["Linux", "curl -i -H \"Range: bytes=0-511\" " + url],
          ["Windows", "curl.exe -i -H \"Range: bytes=0-511\" " + url]
        ];
      }
    },
    relay: {
      name: "Relay Desk",
      about: "A dispatch arrives as numbered datagrams, mixed up and with gaps. Put it together.",
      task: "Ask the badge for your dispatch. It comes as numbered UDP datagrams of 3 characters each, in 12 parts. " +
        "Give the 36 characters in the order of the numbers. For a part that is missing, send AGAIN, your seed and " +
        "its number.",
      hint: "Say HELLO with your seed and keep every datagram. Put the parts in the order of their numbers, not of " +
        "arrival, and drop the copies. HELLO again if some are lost. One number never comes: ask for that one.",
      lesson: "UDP may lose, repeat and reorder datagrams, and it does not send again by itself. Sequence numbers " +
        "let the receiver sort the parts, drop copies and ask for what is missing.",
      address: function () { return "192.168.4.1, UDP port 4210"; },
      commands: function (seed) {
        const nc = "echo \"HELLO " + seed + "\" | nc -u -w 2 192.168.4.1 4210";
        return [
          ["macOS", nc],
          ["Linux", nc],
          ["Windows (PowerShell)", "$u=[Net.Sockets.UdpClient]::new(); $u.Client.ReceiveTimeout=2000; " +
            "$m=[Text.Encoding]::ASCII.GetBytes(\"HELLO " + seed + "\"); " +
            "$null=$u.Send($m,$m.Length,\"192.168.4.1\",4210); $e=[Net.IPEndPoint]::new(0,0); " +
            "try { while($true) { [Text.Encoding]::ASCII.GetString($u.Receive([ref]$e)) } } catch {}"]
        ];
      }
    },
    zones: {
      name: "Split Jurisdiction",
      about: "Two name servers share the way to a parcel's desk. Follow their replies.",
      task: "Ask the server at 192.168.4.1, port 5300, for the SRV record of _parcel._tcp.SEED.example, with your " +
        "seed for SEED. Follow the replies to a page of the badge and give the receipt of 8 characters.",
      hint: "Read every section of a reply, not only the answer. A referral says whom to ask next, an alias which " +
        "name to ask about. An SRV record names a host, and the lowest priority number goes first.",
      lesson: "DNS answers can point further: a referral hands a subdomain to another server, a CNAME renames the " +
        "question, and SRV records say which hosts offer a service. Try the lowest priority first.",
      address: function () { return "192.168.4.1, DNS on UDP ports 5300 and 5301"; },
      commands: function (seed) {
        const name = "_parcel._tcp." + seed + ".example";
        const dig = "dig @192.168.4.1 -p 5300 " + name + " SRV";
        return [
          ["macOS", dig],
          ["Linux", dig],
          ["Windows", "nslookup -debug -port=5300 -type=SRV " + name + ". 192.168.4.1"]
        ];
      }
    }
  };

  let me = null; // the player and their rounds, or null without a session
  let known = false; // the badge has said which
  let table = null; // the leaderboard
  let home = null; // the nodes of the start view
  const chains = {}; // what ends the requests for each purpose
  let talk = null; // the message form, made once: what is typed stays
  let sent = null; // the last message and its ID, until the badge has it

  function drop(path) {
    if (chains[path]) chains[path]();
    delete chains[path];
  }

  // Asks until the badge answers, at most TRIES times. tell() gets a text
  // while it does not, and done() its reply. A repeated request changes nothing
  // twice. Each path has one chain of requests: a new one ends the old one.
  // stopped() is called when the last try failed, and returns what the button
  // "Try again" does.
  function call(path, body, tell, done, stopped) {
    let pause = 2;
    let tries = 0;
    let timer = 0;
    let request = null;
    let live = true;
    drop(path);
    chains[path] = function () {
      live = false;
      clearTimeout(timer);
      // An answer or a join that is on its way may still arrive.
      if (request && !body) request.abort();
    };
    function again(text, seconds) {
      if (tries < TRIES) {
        tell(text + " Trying again in " + seconds + " seconds.");
        timer = setTimeout(send, seconds * 1000);
        return;
      }
      const next = stopped ? stopped() : function () { call(path, body, tell, done); };
      tell(text, button("Try again", "plain", function () {
        tell("Asking the badge.");
        next();
      }));
    }
    function later(text) {
      again(text, pause);
      pause = Math.min(pause * 2, 8);
    }
    function send() {
      const stop = request = new AbortController();
      tries += 1;
      const clock = setTimeout(function () { stop.abort(); }, PATIENCE);
      const options = { cache: "no-store", credentials: "same-origin", signal: stop.signal };
      if (body) {
        options.method = "POST";
        options.headers = { "Content-Type": "application/json" };
        options.body = JSON.stringify(body);
      }
      fetch(path, options).then(function (reply) { return reply.json(); }).then(function (reply) {
        clearTimeout(clock);
        if (!live) return;
        if (reply.err === "busy") later("The badge is busy.");
        else if (reply.err === "store") later("The badge could not save this.");
        else if (reply.err === "wait") again("Too many wrong tries.", Math.ceil(reply.ms / 1000));
        else {
          tell("");
          done(reply);
        }
      }, function () {
        clearTimeout(clock);
        if (live) later("No answer from the badge. Is your phone still in its network?");
      });
    }
    send();
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function teller(node) {
    return function (text, more) {
      node.textContent = text;
      if (more) node.append(more);
    };
  }

  function random(length) {
    const bytes = crypto.getRandomValues(new Uint8Array(length));
    return Array.from(bytes, function (n) { return n.toString(16).padStart(2, "0"); }).join("");
  }

  // The cookie is there before the request, so after a lost reply or a reload
  // the badge still knows this browser. A browser keeps its token, or a second
  // try or a second tab would lose the session of the first.
  function token() {
    const old = /(?:^|; )ctf=([0-9a-f]{32})(?:;|$)/.exec(document.cookie);
    return old ? old[1] : random(16);
  }

  function join() {
    const form = home; // The view may be another one when the reply comes.
    const nick = form.nick.value.trim();
    if (!nick) {
      form.says.textContent = REFUSED.nick;
      return;
    }
    if (form.enter.disabled) return;
    function lock(on) { form.enter.disabled = form.nick.disabled = on; }
    lock(true);
    drop("/api/me"); // What it says about this browser is old by now.
    form.asks.textContent = "";
    form.says.textContent = "Joining.";
    document.cookie = "ctf=" + token() + "; path=/; max-age=86400; samesite=strict";
    call("/api/join", { nick: nick, n: random(8) }, teller(form.says), function (reply) {
      if (!reply.err) {
        take(reply);
        page.rest();
        home.title.focus();
        return;
      }
      lock(false);
      form.says.textContent = REFUSED[reply.err] || "The badge refused this.";
    }, function () {
      lock(false);
      return join;
    });
  }

  function take(reply) {
    if (known && JSON.stringify(reply) === JSON.stringify(me)) return;
    me = reply.err ? null : reply;
    known = true;
    drawPlayer();
  }

  function drawPlayer() {
    clear(home.player);
    if (!known) {
      home.player.append(el("p", {}, "Asking the badge for your game."));
    } else if (me) {
      home.title = el("h2", { tabindex: "-1" }, "You play as " + me.nick);
      home.player.append(home.title, el("p", {}, "You have " + me.points + " points."));
      me.ch.forEach(function (item) {
        const name = LIVE[item[0]] ? LIVE[item[0]].name : page.NAMES[item[0]];
        const about = LIVE[item[0]] ? LIVE[item[0]].about : page.ABOUT[item[0]];
        home.player.append(
          el("p", {}, el("strong", {}, name + "."), " " + about + (item[2] ? " Solved." : "")),
          button(item[2] ? "Play " + name + " again" : "Play " + name + " for " + item[1] + " points",
            item[2] ? "plain" : "", function () { location.hash = "#" + item[0] + "." + item[3]; }));
      });
      if (!me.ch.length) home.player.append(el("p", {}, "This game has no rounds to play here."));
    } else {
      home.nick = el("input", { type: "text", id: "nick", maxlength: "16", autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
      home.nick.addEventListener("keydown", function (event) { if (event.key === "Enter") join(); });
      home.enter = button("Join the game", "", join);
      home.player.append(
        el("h2", {}, "Join"),
        el("p", { class: "note" }, el("strong", {}, "Your nickname and your points are public."),
          " Everybody sees them on the badge and on this page. Take a pseudonym and not your real name."),
        el("label", { for: "nick" }, "Nickname"), home.nick,
        el("p", { class: "small" }, "If you have played here before, the same nickname brings your points back."),
        home.enter, home.says);
    }
  }

  function drawTable() {
    clear(home.table);
    if (!table) return;
    home.table.append(el("p", { class: "small" }, "Season " + table.season + (table.open ? "" : ". No new players at the moment.")));
    if (!table.rows.length) {
      home.table.append(el("p", {}, "Nobody has points yet."));
      return;
    }
    const body = el("tbody", {});
    table.rows.forEach(function (row) {
      body.append(el("tr", {}, el("td", {}, String(row[0])), el("td", {}, row[1]), el("td", {}, String(row[2]))));
    });
    home.table.append(el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Rank"), el("th", {}, "Nickname"), el("th", {}, "Points"))), body));
  }

  function refresh() {
    const says = home.tableSays;
    call("/api/board", null, teller(says), function (reply) {
      table = reply.err ? null : reply;
      drawTable();
      drawTalk();
    });
  }

  // The text as the badge takes it: valid UTF-8, lines that end in a line
  // feed, and a space for any other control character.
  function clean(text) {
    return new TextDecoder().decode(new TextEncoder().encode(text))
      .replace(/\r\n?/g, "\n").replace(/[\x00-\x09\x0b-\x1f\x7f-\x9f]/g, " ");
  }

  function size(text) { return new TextEncoder().encode(text).length; }

  function counter(field, most, out) {
    const n = size(clean(field.value));
    out.textContent = n + " of " + most + " bytes" + (n > most ? ". Too long." : "");
  }

  function count() {
    counter(talk.note, NOTE_MAX, talk.noteSize);
    counter(talk.contact, CONTACT_MAX, talk.contactSize);
  }

  // What the last try said is not about a text that has changed since.
  function typed() {
    if (!talk.waiting) talk.says.textContent = "";
    count();
  }

  function lock(on) { talk.enter.disabled = talk.note.disabled = talk.contact.disabled = on; }

  function makeTalk() {
    const note = el("textarea", { id: "note", rows: "5", autocomplete: "off", "aria-describedby": "note-size" });
    const contact = el("input", { type: "text", id: "contact", autocomplete: "off", autocapitalize: "off",
      spellcheck: "false", "aria-describedby": "contact-size" });
    const noteSize = el("p", { id: "note-size", class: "small" });
    const contactSize = el("p", { id: "contact-size", class: "small" });
    note.addEventListener("input", typed);
    contact.addEventListener("input", typed);
    const says = el("p", { role: "status" });
    const enter = button("Send the message", "", deliver);
    const form = el("div", { hidden: "" },
      el("p", {}, "You need not play. Write a message, a contact or both."),
      el("p", { class: "note" }, el("strong", {}, "The wearer keeps it on the badge until they delete it."),
        " It is stored there as plain text and does not appear on the leaderboard. This hotspot is shared and the " +
        "page uses plain HTTP, so send nothing secret. A contact is optional, and a public handle will do. No reply " +
        "comes through this page."),
      el("label", { for: "note" }, "Your message"), note, noteSize,
      el("label", { for: "contact" }, "Contact, if you want (email, handle, phone or link)"), contact, contactSize,
      enter, says);
    const paused = el("p", { hidden: "" }, "Messages are paused at the moment.");
    return {
      node: el("section", {}, el("h2", {}, "Leave a message"), paused, form),
      form: form, paused: paused, note: note, contact: contact, noteSize: noteSize, contactSize: contactSize,
      enter: enter, says: says,
      waiting: false // a message is sent and has no final answer
    };
  }

  // Nothing shows before the badge has said whether messages are open. A form
  // with a message on its way stays, or nobody could send it again.
  function drawTalk() {
    const on = Boolean(table && table.messages);
    talk.form.hidden = !on && !talk.waiting;
    talk.paused.hidden = !table || on;
  }

  function deliver() {
    if (talk.enter.disabled) return;
    const note = clean(talk.note.value);
    const contact = clean(talk.contact.value);
    if (!(note + contact).trim()) {
      talk.says.textContent = "Write a message or a contact first.";
      return;
    }
    if (size(note) > NOTE_MAX || size(contact) > CONTACT_MAX) {
      talk.says.textContent = "This is too long. Make it shorter.";
      return;
    }
    // One ID for each message. The badge stores a repeat of it only once.
    if (!sent || sent.note !== note || sent.contact !== contact) sent = { note: note, contact: contact, sub: random(8) };
    lock(true);
    talk.waiting = true;
    talk.says.textContent = "Sending.";
    const tell = teller(talk.says);
    call(MESSAGE, sent, function (text, more) {
      tell(more ? text + MAYBE : text, more); // a button comes after the last try
    }, function (reply) {
      lock(false);
      talk.waiting = false;
      if (reply.ok) {
        sent = null;
        talk.note.value = talk.contact.value = "";
        count();
        talk.says.textContent = "Delivered. The badge has saved your message.";
      } else {
        talk.says.textContent = UNDELIVERED[reply.err] || "The badge did not accept this message.";
      }
    }, function () {
      lock(false);
      return deliver;
    });
  }

  // The start view. The message form follows the leaderboard and needs no
  // session.
  function start(malformed) {
    const says = el("p", { class: "small" });
    home = { asks: says, player: el("div", {}), table: el("div", {}), tableSays: el("p", { class: "small" }), says: el("p", { role: "status" }) };
    if (!talk) {
      talk = makeTalk();
      count();
    }
    drawPlayer();
    drawTable();
    drawTalk();
    call("/api/me", null, teller(says), function (reply) {
      // A form that somebody is filling in stays.
      if (!known || me || !reply.err) take(reply);
    });
    refresh();
    const nodes = [
      el("h1", { tabindex: "-1" }, "Find the missing parcel"),
      el("p", {}, "A parcel has disappeared between citizen service desks. Each round is a small puzzle about how " +
        "a network works and restores one part of the parcel's journey.")
    ];
    if (malformed) nodes.push(el("p", { class: "note" }, el("strong", {}, "This address does not name a round.")));
    return nodes.concat(says, home.player, el("h2", {}, "Leaderboard"), home.table, home.tableSays,
      button("Refresh the leaderboard", "plain", refresh), talk.node);
  }

  // What follows a right answer. code() makes the section with the six
  // buttons, for a round that is played on the badge itself.
  function solved(id, seed, answer, code) {
    const heading = el("h2", { tabindex: "-1" }, "Your points");
    const says = el("p", { role: "status" });
    const more = el("div", {});
    const lesson = el("div", {}, el("h2", {}, "What this round shows"), el("p", {}, Rounds.LESSONS[id]));
    function send() {
      clear(more);
      says.textContent = "Sending your answer to the badge.";
      call("/api/answer", { id: id, seed: Rounds.hex(seed, 8), answer: answer }, teller(says), function (reply) {
        if (reply.ok) {
          says.textContent = (reply.new ? "The badge has saved your answer." : "The badge had this answer already.") +
            " You have " + reply.points + " points.";
          more.append(el("p", {}, "Your flag: " + reply.flag));
        } else if (reply.err === "sid" || reply.err === "args") {
          says.textContent = "This phone does not play this round, so it gets no points here. If you play on the badge itself, use the code.";
          lesson.hidden = true;
          more.append(code().node);
        } else {
          says.textContent = reply.err === "full" ? "The badge has no room for more points. Tell its wearer."
            : "The badge did not accept this answer.";
          more.append(button("Send it again", "plain", send));
        }
      });
    }
    send();
    return { node: el("section", {}, heading, says, more, lesson), heading: heading };
  }

  // The view of a live round, or null if the fragment names none. It asks the
  // badge only when an answer is sent. The lesson shows once the points are
  // there.
  function live(hash) {
    const match = LIVE_FRAGMENT.exec(hash);
    if (!match) return null;
    const id = match[1];
    const seed = match[2];
    const round = LIVE[id];
    const says = el("p", { role: "status" });
    const flag = el("p", {});
    const solvedBefore = me && me.ch.some(function (item) { return item[0] === id && item[2]; });
    const lesson = el("div", solvedBefore ? {} : { hidden: "" },
      el("h2", {}, "What this round shows"), el("p", {}, round.lesson));
    const field = el("input", { type: "text", id: "answer", autocomplete: "off", autocapitalize: "off",
      spellcheck: "false", maxlength: "200" });
    const send = button("Send the answer", "", function () {
      const answer = field.value.trim();
      flag.textContent = "";
      if (!answer) {
        says.textContent = "Type the answer first.";
        return;
      }
      const body = { id: id, seed: seed, answer: answer };
      // The badge closes the connection of a longer request.
      if (size(JSON.stringify(body)) > ANSWER_MAX) {
        says.textContent = "That answer is too long for the badge.";
        return;
      }
      says.textContent = "Sending your answer to the badge.";
      call("/api/answer", body, teller(says), function (reply) {
        if (reply.ok) {
          says.textContent = (reply.new ? "The badge has saved your answer." : "The badge had this answer already.") +
            " You have " + reply.points + " points.";
          flag.textContent = "Your flag: " + reply.flag;
          lesson.hidden = false;
          field.value = "";
        } else if (reply.ok === false) {
          says.textContent = "That is not right.";
        } else if (reply.err === "sid" || reply.err === "args") {
          says.textContent = "This browser does not play this round. Join the game here first, then open the round " +
            "from your list.";
        } else {
          says.textContent = reply.err === "full" ? "The badge has no room for more points. Tell its wearer."
            : "The badge did not accept this answer.";
        }
      });
    });
    field.addEventListener("keydown", function (event) { if (event.key === "Enter") send.click(); });
    const commands = el("div", {});
    round.commands(seed).forEach(function (pair) {
      commands.append(el("p", {}, el("strong", {}, pair[0])), el("code", { class: "command" }, pair[1]));
    });
    return {
      name: round.name,
      nodes: [
        el("h1", { tabindex: "-1" }, round.name),
        el("p", { class: "small" }, "Round " + id + " " + seed),
        el("p", {}, round.task),
        el("p", { class: "note" }, el("strong", {}, "Play it on a laptop"), " in the badge's Wi-Fi. A phone with a " +
          "terminal works too. Type the answer on the page where you joined."),
        el("p", {}, "Address: ", el("code", { class: "command" }, round.address(seed))),
        el("h2", {}, "Example commands"),
        commands,
        el("details", {}, el("summary", {}, "Hint"), el("p", {}, round.hint)),
        el("label", { for: "answer" }, "Your answer"),
        field,
        send,
        says,
        flag,
        lesson,
        el("a", { class: "link", href: "#" }, "All rounds")
      ]
    };
  }

  // The view changes: nothing goes on for the old one.
  function leave() {
    Object.keys(chains).forEach(drop);
    if (talk && talk.waiting) {
      lock(false);
      talk.says.textContent = "Not known to be delivered. Send it again.";
    }
  }

  return { start: start, solved: solved, leave: leave, live: live };
};
