# Card faces

All 52 card faces live in `backend/project/app/static/app/cards/` and come from
Adrian Kennard's standard deck: <https://www.me.uk/cards/standard/>.

They are released under **Creative Commons Zero (CC0 1.0 Universal)** — public
domain, no attribution required, commercial use allowed. Attribution is recorded
here anyway so the provenance is obvious:

> SVG playing cards © Adrian Kennard, released under CC0 1.0 Universal.
> Source: <https://www.me.uk/cards/>

## How they are used

`_card_face()` in `app/views/hand.py` renders every card as

```html
<img class="pcard-face" src="/static/app/cards/AS.svg" alt="♠A">
```

which fills the `.pcard` box (aspect ratio 5:7, the same as the card box, so the
artwork is never distorted). The hand, the current trick, the dummy and the
four-hands review grid all go through this one function, so they always agree.

File naming is `<rank><suit>.svg`: rank `A`, `2`–`9`, `T` (ten), `J`, `Q`, `K`;
suit `S`, `H`, `D`, `C`. For example `TS.svg`, `QH.svg`, `KC.svg`.

## If you replace them

- A 5:7 face (2.5in × 3.5in) scales to the card box without distortion.
- Prefer SVG, or raster at ≥2× the displayed size (cards are ~93px wide on desktop).
- Keep the `<rank><suit>.svg` naming, or update `RANK_FILE_LABEL` /
  `SUIT_LETTER_BY_NAME` in `app/views/hand.py`.
- Check the licence of the new deck; the CC0 status above applies only to these files.