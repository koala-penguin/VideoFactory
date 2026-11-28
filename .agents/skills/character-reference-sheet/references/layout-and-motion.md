# Layout and motion reference

## Camera convention

Use character-local yaw; 0° is the front, +90° looks at the character's anatomical right side, 180° is the back, and -90° looks at the anatomical left side. In a two-dimensional generated image, these are requested target views, not measured camera calibration. Camera elevation +25° is above eye level looking down; -25° is below eye level looking up. The character holds the same neutral pose while the camera changes location.

### Suggested master sheet

- Top: large hero portrait, eight distinct eye-level head views and four oblique head views (front-right high, front-left high, front-right low, front-left low). Add straight high/low if space permits.
- Middle: eight full-body views in one row or two aligned rows; construction close-ups and expressions in a compact block.
- Bottom: motion strips with 6–8 key poses each, ordered left to right. Use matching ground planes and stable camera per strip. No printed labels or panel numbers.

In a small canvas, omit optional expressions and extra detail panels before reducing required turnaround and motion coverage. A visually clear 24-panel sheet is better than 60 unreadable panels. For separate sheets, give each study more resolution.

## Motion design examples

- Walk cycle: right contact, right loading/down, passing, rising, left contact, left loading/down, passing, rising. Arms counter-swing naturally; keep planted feet coherent and show plausible weight transfer.
- Run cycle: contact, compression, push-off, flight, opposite contact, compression, push-off, flight. Avoid merely repeating walking poses with a forward lean.
- Gesture/action: neutral ready stance, anticipation, initiation, peak action, follow-through, recovery. Adapt to character role: command gesture, spellcasting, athletic movement, expressive interaction, or a fictional warrior's stylized action pose. Do not introduce an unsupported weapon or mount simply to fill a panel.
- Secondary motion: hair, cloak, tassels, fabric and equipment should respond to movement with plausible lag and settle; keep attachment points stable.

Motion panels are conceptual keyframes, not validated animation or an exact rig. Never advertise an actual animation unless generated as such.

## Example application: fictional Han / Three Kingdoms warrior

A user provides a realistic portrait of a warrior wearing a weathered steel helmet, engraved aged-bronze trim and side guards, tall black horsehair plume, muted plum collar, red chin ties, gray garment, riveted steel chest plates, and distinctive black moustache. Preserve those visible identity anchors and photographic CGI style. Use the prior accepted design for the lower body if available; otherwise extend the costume conservatively with period-inspired armor, fabric, and boots. The result is a fictional concept, not a claim of historical archaeological accuracy.

Suggested actions: grounded walk, run, turn, command gesture, ready pose, and an optional action sequence appropriate to the established equipment. Include mounted poses only when requested or already part of the accepted design. Use dark neutral studio backgrounds when the silhouette remains visible. No characters, writing, or labels anywhere in the sheet.

## Acceptance scenarios

These are manual test cases for future use, not executed image-generation tests.

| Request | Expected behavior |
| --- | --- |
| Uploaded warrior portrait + "reference sheet, all angles and motion" | Image generation using the source, text-free master sheet, distinct front/back/sides/diagonals, motion and details. |
| Existing sheet + "remove all writing" | Edit from the source and accepted sheet, remove text and graphic decoration, retain design. |
| Uploaded robot + "8-angle turnaround only" | Eight neutral full-body directions, no unrequested portraits or motion. |
| Uploaded fantasy character + "separate body, head and motion sheets" | Three separate requested images, consistent source identity across outputs. |
| "Make a GIF walk cycle" | Actual animation only if supported, otherwise clearly disclose inability; do not pass off a static sheet as a GIF. |
| "Create a precise editable 3D rig" | Do not substitute an image for a rig or claim measured accuracy. |
