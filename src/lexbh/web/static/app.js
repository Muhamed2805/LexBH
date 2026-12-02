"use strict";

const form = document.getElementById("form");
const question = document.getElementById("question");
const submit = document.getElementById("submit");
const statusLine = document.getElementById("status");
const results = document.getElementById("results");

const jurisdictions = {
  BIH: "Bosna i Hercegovina",
  FBIH: "Federacija BiH",
  RS: "Republika Srpska",
  BD: "Brčko distrikt BiH",
};

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function citationCard(citation, open) {
  const card = document.createElement("details");
  card.open = open;
  const title = citation.article_title ? ` – ${citation.article_title}` : "";
  card.append(element("summary", `${citation.article_label}${title}`));
  const source = [
    citation.law_title,
    jurisdictions[citation.jurisdiction],
    citation.gazette_citation,
  ].filter(Boolean);
  card.append(element("p", source.join(" · "), "source"));
  card.append(element("blockquote", citation.quote));
  return card;
}

function show(answer) {
  if (answer.status === "no_answer") {
    statusLine.textContent =
      "Nisam našao član koji odgovara na ovo pitanje. Pokušajte ga napisati drugim riječima.";
    return;
  }
  statusLine.textContent = "Članovi zakona najbliži pitanju:";
  results.replaceChildren(
    ...answer.citations.map((citation, index) => citationCard(citation, index === 0)),
  );
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submit.disabled) return;
  submit.disabled = true;
  results.replaceChildren();
  statusLine.textContent = "Tražim…";
  try {
    const response = await fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: question.value }),
    });
    if (response.status === 422) {
      statusLine.textContent = "Pitanje mora imati između 3 i 500 znakova.";
    } else if (!response.ok) {
      statusLine.textContent = "Odgovori trenutno nisu dostupni.";
    } else {
      show(await response.json());
    }
  } catch {
    statusLine.textContent = "Nema veze sa serverom.";
  } finally {
    submit.disabled = false;
  }
});

question.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!submit.disabled) form.requestSubmit();
  }
});
