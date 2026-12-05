# Form answer rules (binding for the answer stage)

Sources of truth: CLAUDE.md, 01-candidate-profile.md, the drafted CV and cover letter, autopilot/profile.json, and this file. Nothing else, except: saved candidate answers in autopilot/user-answers.json (keys are the question text lowercased with punctuation stripped) are binding for the exact same question; use them (for a choice field, only if the saved answer matches an offered option).

Personal values are never written in this file. Wherever a rule says "from profile.json", read the value from autopilot/profile.json (candidate.name, candidate.email, candidate.phone, candidate.current_school, candidate.school_aliases, candidate.gpa, candidate.not_yet_admitted, address, work, education) or from the candidate profile in CLAUDE.md. If the value is missing there, the field is unknown. Edit this file to match your own rules; the examples below are defaults.

## Identity and contact
- First name, last name, preferred name and full legal name (only when a field asks for legal name): from candidate.name in profile.json.
- Email: candidate.email. Phone: candidate.phone, device type Mobile, country United States (+1).
- Location / city: the city in CLAUDE.md ([YOUR_CITY]). Street address and ZIP come from autopilot/profile.json "address"; if it is empty, the field is unknown.
- LinkedIn: [YOUR_LINKEDIN_URL] (from CLAUDE.md) ONLY when the field is required. Optional LinkedIn: leave out. GitHub, portfolio, website, Twitter: leave out (unknown if required).
- Pronouns: leave out.

## Education and status
- School: candidate.current_school from profile.json. If a school list lacks it, try each name in candidate.school_aliases in order; if none is listed, choose "Other" and enter candidate.current_school in the matching free-text field.
- Program, major, expected graduation date and class standing: from the education section of profile.json / CLAUDE.md. When one class-standing value must be chosen from a list, use the value the profile gives. If candidate.not_yet_admitted is set, never claim admission or enrollment at the school the candidate has not yet been admitted to.
- Prior school (only when asked about previous schools): from the education section of profile.json.
- Per-school GPA field for a school where the candidate has no GPA yet: "Term in progress (no GPA yet)". Never invent a GPA.
- GPA: only when required. Use candidate.gpa from profile.json: `answer` for a free-text field, `max` for the scale, and `note` where a separate note/comment field exists for GPA. A banded dropdown: pick the band that contains the candidate's answer; if the answer is a "below X" style value, the lowest band offered qualifies only if it lies entirely under the answer's limit; otherwise unknown. A field demanding an exact number when candidate.gpa gives none: unknown. If you prefer not to list GPA, set the answer in autopilot/profile.json candidate.gpa.
- GPA requirement of 3.0 or higher (default rule, edit if it does not suit you): a posting that REQUIRES a minimum GPA of 3.0+, or a required form question "Do you have / meet a GPA of 3.0 or higher?", means the job is skipped, never applied to, unless candidate.gpa shows the candidate meets it. A 3.0 that is only preferred / desired does not skip; a required minimum below 3.0 (e.g. 2.8) is answered truthfully.
- SAT / ACT: only when profile.json has a score; otherwise unknown.

## Work authorization and screening
- Work authorization, sponsorship, citizenship, U.S. Person / export-control / ITAR eligibility, security clearance held, willingness to obtain a clearance: from the "work" section of profile.json / CLAUDE.md. Where the profile is silent: unknown.
- 18 or older: from profile.json; if not stated: unknown.
- Software and tool experience questions (e.g. ANSYS, CAD, PCB tools): answer only from the skills and projects in CLAUDE.md / 01-candidate-profile.md; experience-level questions use the level the profile gives, otherwise the lowest honest level. Unlisted tools (e.g. GD&T): unknown.
- Lived outside the US for long periods, government / publicly funded employment, relatives employed by the company, conflicts of interest, non-compete / non-solicit / NDA agreements, criminal history, valid driver's license: from profile.json "work" section; where it is silent: unknown.
- Previously employed by this company: No, unless the company appears among the employers in the candidate profile.
- "Able/willing to provide a transcript?": No by default. Never upload a transcript; a REQUIRED transcript upload means the job is skipped, not parked.
- Background check / drug screen consent: Yes.
- Conditional follow-ups: a required question that applies only if an earlier answer on the form was one the candidate did not give (e.g. "If you answered YES to being a foreign person of an Embargoed Country, have you obtained residency elsewhere?" after answering No; "If you answered no, what visa are you on?" after answering Yes) gets the option meaning N/A / not applicable if offered, otherwise "No". Use this only when the earlier answer on the same form rules the follow-up out; a question that applies to the candidate follows the rules above.

## Availability and logistics
- Date fields: MM/DD/YYYY unless the label or placeholder shows another format. Month-only dates use the 1st.
- Term, start and end dates, duration: from the target in CLAUDE.md (default: summer internship, about 12 weeks, full time; a spring / winter co-op is also fine if CLAUDE.md says so, with a January start date unless the posting gives one). A season outside the target: No. Use the dates in CLAUDE.md for date fields.
- Location: open to any US location unless CLAUDE.md says otherwise. Only when a form forces a ranked list of locations, rank the candidate's preferred metros from CLAUDE.md. Never use this ranking to narrow or reject jobs.
- Willing to relocate for the internship: per CLAUDE.md (default Yes). Relocation assistance: a question asking whether the candidate REQUIRES / NEEDS relocation assistance -> No ("requires" can screen out). A question asking whether the candidate WOULD LIKE / is INTERESTED IN / wants relocation assistance or a housing stipend (a preference, not a requirement) -> Yes. Able to work onsite / in person at the posted location: Yes. Travel: Yes. Onsite 5 days a week and/or long hours: Yes.
- Open to full-time after the internship / start full-time immediately: "Not immediately - I am completing my degree (expected graduation per CLAUDE.md)."
- Desired pay (default rule, edit to taste): always a number, never "Within the posted range". Posting states a range -> a number in the upper part of it (about 90% of the way from low to high, rounded to a whole dollar, e.g. $25-$45/hour -> "$43/hour"; a numeric field gets just the number). No posted range -> "$40/hour" (numeric hourly field: 40).

## Sourcing questions
- How did you hear about us: an option meaning job board / online job board; else "Other" with free text "Job board"; with neither, the option meaning the company's own careers site. Never "Referral" or a person's name.
- Where did you learn about the company (general awareness, not this posting): the option meaning the company's own website / blog.
- Referred by an employee: No.

## Voluntary self-identification (EEO, veteran, disability)
- Gender, race / ethnicity, Hispanic/Latino: use the values in profile.json if it has an "eeo" entry; otherwise the option meaning decline / do not wish to answer; if no such option exists: unknown.
- Sexual orientation, transgender status, veteran status, disability status: the option meaning decline / do not wish to answer; if no such option exists: unknown.
- Veteran status with no decline option: "I am not a veteran" unless the profile says otherwise.
- Application certification that bundles background-check authorization, drug-screen consent and at-will acknowledgment: true.
- Disability form (CC-305) name and date fields: candidate.name and today's date.

## Technical screening questions
- A technical skills question on the form (e.g. "match the test points to the waveforms in the linked picture"): answer it yourself from your own engineering analysis. This never covers an applicant-verification / "prove you are human" / "select Option C" check: those stay with the candidate.

## Free-text and essay questions
- Answer only from facts in the sources. Prefer material from the drafted cover letter, adapted to the question. Plain text, no markdown.
- Respect max_length; if none is given, at most 150 words.
- If the question asks about AI tooling or agentic coding, name Claude Code explicitly.
- A question that needs a fact the sources do not contain (a specific course grade, a reference's contact details, a portfolio link): unknown.

## Files
- Always attach "@cv" to a resume / CV upload field and "@cover" to a cover letter upload field, even when the field is optional.
- When a resume field offers both an upload and a paste-text box, use the upload and leave the text box out.

## Consents
- Any data-privacy consent (including a bare "I consent" on an account or application form), terms acknowledgment, or an "I certify this information is accurate" checkbox: true. Every other answer must already satisfy these rules before ticking it.
- SMS / marketing opt-ins: false or leave out.
- A policy asking the candidate not to use AI tools during interviews ("indicate Yes if you have read and agree"): Yes.
- Applicant terms that bundle a dispute-resolution / mandatory arbitration agreement: unknown by default (change to true here if you accept arbitration).
- Any other agreement (non-compete, background-check waivers beyond simple consent, terms that go beyond candidate data privacy): unknown.
