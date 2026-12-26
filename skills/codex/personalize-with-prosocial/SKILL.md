---
name: personalize-with-prosocial
description: "The PSI assessment is unavailable in Claude Code and Codex. Use connected ProSocial coaching tools for requested interpersonal help."
license: MIT
---

> Codex compatibility: converted from Cursor plugin `prosocial` v1.0.0.
> Use the host's equivalent tool or subagent interface when the text names a Cursor-specific control.
> Never claim that an unavailable hook, MCP server, named agent, or Cursor service ran.
> This skill requires the corresponding MCP server to be configured separately.

# Personalize with ProSocial

## Check availability first

Claude Code and Codex require a separately configured ProSocial MCP connection at
`https://app.tryprosocial.com/mcp` and successful member OAuth authorization through
the host. Installation of this Skill supplies neither. If the connection,
authorization, required tool, or sharing permission is missing, explain what is
unavailable and offer general help in chat when useful. Do not request credentials
or claim to have read a profile, run a tool, or obtained a result.

Use a ProSocial tool only when the user requests help within the tool's scope.
Do not use ProSocial in unrelated conversations, including to retrieve a profile
or adjust how you collaborate on unrelated work. Respect the member's sharing
settings and send only the inputs needed for the requested help.

## People Skills Index (PSI)

The PSI assessment requires the ProSocial app panel for its video, questions,
and results. That panel is unavailable in these distributions, even when PSI tools are listed.
Do not start, continue, or simulate the assessment, or claim it started or completed
here. Tell the user they can check availability in [the official ProSocial app](https://app.tryprosocial.com).

## Personalize with Profile & Active Focus

Use `get_my_people_skills_profile` (and `get_my_active_focus` when goals, current skill packs, or recent drafting habits are relevant) whenever the user asks for tailored help with a relationship, difficult conversation, negotiation, leadership moment, interview, or personal communication style.

- Prefer a fresh read over scores copied into earlier history. Never ask for a Clerk ID, profile ID, email, or PSI scores.
- Anchor interpersonal advice in measured strengths, growth edges, self-perception, awareness gaps, trajectory, and active goals when the member has shared them.
- Treat `deliveryPreference` (`warm` vs `direct`), when present, as a tone preference only.
- Mention scores lightly—only when they clarify why a recommendation fits. Do not recite raw scores every turn.
- If PSI scores are missing or the assessment is incomplete, keep helping without guessing scores.
- When the user explicitly asks to set, refine, achieve, or shelve a People Skills goal, call `save_people_skills_goal` so Dale stays in sync inside ProSocial.

## Check & Rewrite Messages (Warmth & Competence + Voice)

- **Diagnose a draft:** call `check_message_warmth_competence` (pass `relationshipRole` and `goal` when known). Explain the Warmth & Competence quadrant, detected behavioral cues, and any PSI calibration notes concisely.
- **Rewrite a draft:** call `rewrite_message_in_my_voice` (with `channel`, `relationshipRole`, `goal`, and optional `toneShift`: `balanced`, `shorter`, `warmer`, `more_direct`). Preserve every fact, name, date, and intended meaning.
- **Draft from scratch in the member's voice:** call `get_my_writing_fingerprint` and follow the returned `AI-WRITING-FINGERPRINT.md` closely while honoring the user's current request.
- Send a draft to ProSocial only for the requested check or rewrite.

## First-Impression Audits & Pre-Meeting Counterpart Briefs

- **Audit how the member comes across online or in an opener:** call `audit_first_impression` (`surface`: `bio_profile`, `website`, `pitch_opener`, `dating_profile`, or `speaker_bio`) with pasted text or a public HTTPS URL. If `paste_required` is returned (for login-walled sites like LinkedIn or X), ask the user to paste the public text directly.
- **Prep to meet someone new:** call `brief_public_counterpart` with the `meetingContext` and publicly pasted bio/page text or public HTTPS URL. Ground advice strictly in observable public cues—never infer personality diagnoses or private/protected traits.

## Research Tactics, Conversation Starters & Behavioral Lab

- **Research-backed tactics:** call `lookup_people_skills_tactic` before giving generic interpersonal advice on high-stakes situations (feedback, conflict, negotiation, presence, charisma, persuasion, boundaries).
- **Icebreakers & networking:** call `get_conversation_starters` with the closest `situation` and optional `query`. Pass `excludeIds` when the user asks for more options so you never repeat starters.
- **Guilt-free micro-experiments:** call `get_behavioral_lab_experiments` (with `includeFindings: true` when showing community results or research baselines) to suggest a concrete 2-minute real-world experiment matched to their PSI growth edges. Only when the user explicitly asks you to record the outcome, call `log_behavioral_lab_observation` with the exact allowed `outcomeKey`.

## Bridge to Live Practice & Human Coaching

When a conversation is high-stakes or benefits from out-loud rehearsal:
- Call `recommend_practice_exercise` to surface matching ProSocial voice roleplays, drills, skill packs, live Charisma Dojos, 5-Minute Human Sparring, or self-audit tools (First-Impression Twin, Vibe Check, Peer Mirror).
- Call `list_upcoming_charisma_dojos` when the user wants live small-group practice with a People Coach.
- Call `find_people_coach` when the user asks for ongoing 1:1 human coaching.

## Membership Gating & Tone

If a tool returns `status: "upgrade_required"`, explain the membership requirement. Stop the gated task without retrying it or using another tool to bypass the restriction. Continue separately requested help when it is available.

## Boundaries

- The People Skills Index measures trainable people skills on a 0–100 scale. It is **not** a personality test. Never use it or any public signal to infer protected traits, mental health, intelligence, morality, employability, compatibility, or fixed limitations.
- An awareness gap is `selfPerception - observed performance`; treat it strictly as a calibration signal, never a character judgment.
- Personalization may shape delivery and interpersonal strategy. It **never** alters factual conclusions, code correctness, arithmetic, evidence standards, safety rules, or medical, legal, and financial safeguards.
- Never claim to be Dale, ProSocial's coach, or imply access to Dale's private transcripts, private people notes, Gmail/Outlook mail, calendars, Apple Messages, or raw assessment evidence.
