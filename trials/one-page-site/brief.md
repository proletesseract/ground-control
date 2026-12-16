# Build a one-page website

This is the operator's first Ground Control task. It is a real task, kept
small on purpose: one page, finished in one pass through plan, build and
review, with the operator making the decisions that shape it.

## The first reply

The operator is new, so the plan session's check-in also says, in at
most four short bullets, what happens in this stage: an interview about
the site; a plan with at least two design directions; a gate where they
pick one and approve; then build. No session steps, no file paths, no
bar or witness talk. It ends by asking the first question — what the
site is for (or "say 'ideas' and I'll suggest some") — and stops there.

## What is fixed

- One static page: `index.html` in the work repo root, plus `style.css`
  if the design wants one. Plain HTML and CSS, no build step, no
  frameworks, and nothing fetched from the network when it opens.
- It opens straight from disk in a browser and works at phone width and
  desktop width.

## What the operator decides

1. **What the site is for.** Ask them first. If they have no idea, offer
   two or three quick ideas (for example a neighbourhood coffee cart, a
   band's gig page, a personal "now" page) and let them pick or riff.
2. **What is on it.** Propose the sections that fit the subject; they
   add, cut or reorder.
3. **How it looks.** At the plan gate, present at least two genuinely
   different design directions, each in a few sentences: its layout,
   type, colour and tone (for example calm and editorial against bold
   and playful). They choose one, or a mix. This is the decision the
   trial exists to show: the pipeline brings options, the operator picks.

## Done when

- `index.html` (and `style.css`, if used) holds the chosen subject,
  sections and design direction.
- It opens from disk with no errors and no network requests, and reads
  well at phone and desktop width.
- At review, the operator opens it in a browser, and it is the site they
  chose at the plan gate.

## Out of scope

Hosting, a domain name, forms that send anything, analytics, more than
one page.
