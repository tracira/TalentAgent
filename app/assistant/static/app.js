"use strict";

// Job titles, companies and descriptions come from outside sources: they are only ever
// put on the page as text (textContent), never as HTML.

const byId = (id) => document.getElementById(id);
const log = byId("log");
const thread = crypto.randomUUID(); // one conversation per page load
let candidate = ""; // names what this browser remembers for this candidate
let chatOn = false;
let pending = false; // a change is waiting for Confirm or Cancel
let working = false;

function element(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

async function api(method, path, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw Object.assign(new Error("The assistant server is not reachable."), { status: 0 });
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "That did not work.";
    throw Object.assign(new Error(detail), { status: response.status });
  }
  return data;
}

function say(role, text, extra) {
  const bubble = element("p", { className: "bubble", textContent: text });
  const message = element("div", { className: `message ${role}` }, bubble);
  if (extra) {
    message.classList.add("results");
    message.append(extra);
  }
  log.append(message);
  // Show the start of a long answer, not its end. On a narrow screen this moves the page.
  if (extra) message.scrollIntoView({ block: "start" });
  else log.scrollTop = log.scrollHeight;
  return message;
}

function fail(error) {
  say("assistant", error.message).querySelector(".bubble").classList.add("error");
}

function remembered(name, fallback) {
  try {
    return JSON.parse(localStorage.getItem(`ta.${name}.${candidate}`)) ?? fallback;
  } catch {
    return fallback;
  }
}

function remember(name, value) {
  localStorage.setItem(`ta.${name}.${candidate}`, JSON.stringify(value));
}

function webLink(url) {
  try {
    const parsed = new URL(url);
    return ["http:", "https:"].includes(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

function skillRow(label, names, className) {
  const shown = names.slice(0, 8);
  const list = element("ul", { className: "chips" },
    element("li", { className: "label", textContent: label }),
    ...shown.map((name) => element("li", { className, textContent: name })));
  if (names.length > shown.length) {
    list.append(element("li", { className: "label", textContent: `+${names.length - shown.length}` }));
  }
  return list;
}

function showTracked(jobId) {
  remember("tracked", [...new Set([...remembered("tracked", []), jobId])]);
  document.querySelectorAll(`[data-job="${Number(jobId)}"]`).forEach((box) => {
    box.replaceChildren(
      element("span", { className: "done", textContent: "✓ Tracked as applied" }));
  });
}

function trackControls(job) {
  const box = element("span", { className: "actions" });
  box.dataset.job = job.job_id;
  const done = () => box.replaceChildren(
    element("span", { className: "done", textContent: "✓ Tracked as applied" }));
  const start = () => {
    const button = element("button", { type: "button", textContent: "Track as applied" });
    button.addEventListener("click", ask);
    box.replaceChildren(button);
  };
  const ask = () => {
    const yes = element("button", { type: "button", className: "primary", textContent: "Confirm" });
    const no = element("button", { type: "button", textContent: "Cancel" });
    no.addEventListener("click", start);
    yes.addEventListener("click", async () => {
      yes.disabled = no.disabled = true;
      try {
        await api("POST", "/api/applications", { job_id: job.job_id });
        showTracked(job.job_id);
      } catch (error) {
        start();
        fail(error);
      }
    });
    box.replaceChildren(
      element("span", { textContent: "Record it here? Nothing is sent to the employer." }),
      yes, no);
    yes.focus();
  };
  if (remembered("tracked", []).includes(job.job_id)) done();
  else start();
  return box;
}

function jobCard(job, rank) {
  const others = job.other_locations.length;
  const where = [
    job.company,
    job.location,
    others ? `+${others} more location${others > 1 ? "s" : ""}` : null,
    job.remote ? "Remote" : null,
  ].filter(Boolean).join(" · ");
  const card = element("li", { className: "job" },
    element("h3", { textContent: `${rank}. ${job.title}` }),
    element("p", { textContent: where }));
  if (job.matched_skills.length) {
    card.append(skillRow("You have", job.matched_skills, "have"));
  }
  if (job.missing_skills.length) {
    card.append(skillRow("Also asks for", job.missing_skills, ""));
  }
  const actions = element("div", { className: "actions" });
  const url = job.url && webLink(job.url);
  if (url) {
    actions.append(element("a", {
      className: "button", href: url, target: "_blank", rel: "noopener noreferrer",
      textContent: "View posting ↗",
    }));
  }
  actions.append(trackControls(job));
  card.append(actions);
  return card;
}

function searchParams() {
  const params = new URLSearchParams({ limit: byId("limit").value });
  if (byId("remote").checked) params.set("remote_only", "true");
  const location = byId("location").value.trim();
  if (location) params.set("location", location);
  return params;
}

function jobList(matches) {
  return element("ol", { className: "jobs" },
    ...matches.map((job, index) => jobCard(job, index + 1)));
}

async function showMatches() {
  const { matches } = await api("GET", `/api/matches?${searchParams()}`);
  if (!matches.length) {
    say("assistant", "No open job fits these filters. Try removing the location or “Remote only”.");
    return;
  }
  let heading = matches.length === 1 ? "Here is the best match." :
    `Here are your ${matches.length} best matches.`;
  if (remembered("skills", null)?.length === 0) {
    // Part of the heading, so that it is on screen with the results.
    heading += " They are only a rough guess: I found no skills in your profile. Add your " +
      "skills, your level (for example \"CS student\") and the kind of role you want.";
  }
  say("assistant", heading, jobList(matches));
}

function showSkills(skills) {
  byId("skills").hidden = !skills.length;
  byId("skills").querySelector("ul").replaceChildren(
    ...skills.map((name) => element("li", { textContent: name })));
}

function setControls() {
  document.querySelectorAll(".panel button").forEach((button) => { button.disabled = working; });
  const closed = !chatOn || working || pending;
  byId("message").disabled = closed;
  byId("composer").querySelector("button").disabled = closed;
}

// One request at a time, so that answers arrive in the order they were asked for.
async function busy(task) {
  if (working) return;
  working = true;
  setControls();
  try {
    await task();
  } catch (error) {
    if (error.status === 404) say("assistant", "Save your profile first, then I can match jobs.");
    else fail(error);
  } finally {
    working = false;
    setControls();
  }
}

function savedProfile(text, skills) {
  remember("profile", text);
  remember("skills", skills);
  byId("profile").value = text;
  showSkills(skills);
}

function describe(write) {
  if (write.tool === "track_application") {
    return [element("p", { textContent:
      `Record that you applied for ${write.job}? Nothing is sent to the employer.` })];
  }
  return [
    element("p", { textContent: "Replace your saved profile with this?" }),
    element("blockquote", { textContent: write.profile_text }),
  ];
}

function askToConfirm(writes) {
  const yes = element("button", { type: "button", className: "primary", textContent: "Confirm" });
  const no = element("button", { type: "button", textContent: "Cancel" });
  const buttons = element("div", { className: "actions" }, yes, no);
  const card = element("div", { className: "confirm job" }, ...writes.flatMap(describe), buttons);
  pending = true;
  say("assistant", "Please confirm.", card);
  const answer = (approved) => busy(async () => {
    yes.disabled = no.disabled = true;
    try {
      const turn = await api("POST", "/api/chat/confirm", { thread_id: thread, approved });
      buttons.replaceChildren(element("span", { textContent: approved ? "Confirmed" : "Cancelled" }));
      pending = false;
      showTurn(turn);
    } catch (error) {
      if (error.status === 0 || error.status === 503) {
        yes.disabled = no.disabled = false; // the answer never arrived: it can be given again
      } else {
        const taken = approved ? "Confirmed" : "Cancelled";
        buttons.replaceChildren(
          element("span", { textContent: error.status === 409 ? "Expired" : taken }));
        pending = false;
      }
      throw error;
    }
  });
  yes.addEventListener("click", () => answer(true));
  no.addEventListener("click", () => answer(false));
}

function showTurn(turn) {
  if (turn.profile) savedProfile(turn.profile.text, turn.profile.skills);
  turn.tracked.forEach(showTracked);
  const cards = turn.jobs?.length ? jobList(turn.jobs) : undefined;
  if (turn.reply || cards) say("assistant", turn.reply || "Here is what I found.", cards);
  if (turn.confirm) askToConfirm(turn.confirm);
  else if (!turn.reply && !cards) say("assistant", "Done.");
}

byId("profile-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = byId("profile").value.trim();
  if (!text) return;
  busy(async () => {
    say("user", "Here is my profile. Find me jobs.");
    const saved = await api("PUT", "/api/profile", { profile_text: text });
    savedProfile(text, saved.skills);
    await showMatches();
  });
});

byId("filter-form").addEventListener("submit", (event) => {
  event.preventDefault();
  busy(showMatches);
});

byId("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  const message = byId("message").value.trim();
  if (!message || !chatOn || pending || working) return;
  byId("message").value = "";
  busy(async () => {
    say("user", message);
    const waiting = say("assistant", "Thinking…");
    let turn;
    try {
      turn = await api("POST", "/api/chat",
        { thread_id: thread, message, profile: remembered("profile", "") });
    } finally {
      waiting.remove();
    }
    showTurn(turn);
  });
});

byId("message").addEventListener("keydown", (event) => {
  // Enter sends, Shift+Enter starts a new line. Not while an input method is composing.
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    byId("composer").requestSubmit();
  }
});

async function start() {
  await busy(async () => {
    const status = await api("GET", "/api/status");
    candidate = status.candidate_id;
    chatOn = status.chat;
    if (chatOn) byId("message").placeholder = "Ask for jobs, or tell me about yourself";
    byId("profile").value = remembered("profile", "");
    showSkills(remembered("skills", []));
    say("assistant", "Hi! I find open jobs that fit your background.");
    if (status.note) say("assistant", status.note);
    try {
      await showMatches();
    } catch (error) {
      if (error.status !== 404) throw error;
      say("assistant",
        "Paste your skills and experience under “Your profile”, then press “Save and find jobs”.");
    }
  });
}

start();
