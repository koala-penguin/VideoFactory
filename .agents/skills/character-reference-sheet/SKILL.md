---
name: character-reference-sheet
description: Generate or revise rich, text-free visual character reference sheets from an uploaded character image or a character description, including identity-preserving full-body 360-degree turnarounds, diagonal and high/low head views, expressions, costume and material details, and sequential motion/action studies. Use for character model sheets, game and cinematic assets, 3D modeling references, animation reference boards, 캐릭터 레퍼런스 시트, 턴어라운드, 모션 레퍼런스, and 무문자 캐릭터 설정화. Do not use for ordinary single portraits unless the user requests a reference sheet.
---

# Character Reference Sheet

Create production-oriented visual reference images, not a written character profile. The default output is a richly detailed, coherent, entirely text-free static contact sheet of one character.

## 1. Establish the source of truth

- Inspect the user's supplied image(s) visually. Use the original image as the primary identity reference; when revising an existing sheet, use that sheet as the secondary design reference. Never substitute a verbal description for an available reference image in an image-generation call when the tool can accept the reference itself.
- Lock the visible facial structure, age appearance, silhouette, hairstyle, facial hair, distinctive marks, costume construction, proportions, materials, color palette, rendering style, and visible accessories. Maintain intentional asymmetry and the same anatomical left/right throughout.
- Do not identify a real person from an image. Treat fictional characters as fictional. Do not infer biographical facts from appearance.
- If only a portrait is supplied, design unseen garments and body details conservatively to match the source. Do not present these invented details as verified. Preserve previously accepted additions in revisions unless the user requests changes.
- Respect explicit era, species, art style, attire, aspect ratio, deliverable count, or pose constraints. Do not add horses, weapons, costume changes, or scenery by default unless supported by the source, prior design, or the requested character concept.

## 2. Select a deliverable

- Default: one landscape master sheet, approximately 3:2 or 4:3, at the highest supported practical resolution, with all text forbidden.
- For an explicit request for separate sheets or a production pack, generate independent images for body turnaround, head angles, details/expressions, and motion. Keep the same original reference attached across calls where supported. Do not silently turn a one-sheet request into multiple outputs.
- A motion reference sheet is a static sequence of distinct key poses by default, not a GIF. Create actual animation only if requested and the tool supports it.
- If the user requests exact measured orthographic geometry, a rig, or editable 3D assets, distinguish those from approximate generated reference images. Do not claim a rendered sheet provides measured geometry or working animation.

## 3. Construct the visual plan

Use the following as a coverage target, not a promise that every cell will be rendered correctly in one generation. Prioritize identity, clarity, and distinct angles over panel count. For detailed panel ordering and motion examples read `references/layout-and-motion.md`.

1. Hero portrait: a large, faithful head-and-shoulders view.
2. Full-body turnaround: eight evenly spaced azimuth views (front, front three-quarter right, right profile, rear three-quarter right, back, rear three-quarter left, left profile, front three-quarter left). Identical neutral stance, body scale, camera height, focal length, lighting, and floor alignment. Keep the entire figure visible including hair, boots, and accessories.
3. Head rotation: eight corresponding views, including rear head shape and both profiles. Add high and low camera elevations and oblique high/low views. Vary elevation and yaw deliberately; do not fill the grid with near-duplicate poses.
4. Expressions: neutral, focused, anger, effort, surprise, and a restrained smile when appropriate; no change to underlying identity. Adapt for nonhuman characters.
5. Construction/detail: close views of face, eye, hair, distinctive marks, costume seams, armor or clothing fastenings, hands, footwear, accessories, and material texture as applicable. Avoid inventing unrelated props.
6. Motion: several sequential full-body key poses for a walk, run or other suitable locomotion, plus a character-appropriate gesture/action sequence with anticipation, action, follow-through, and recovery. Keep the viewing angle stable within each sequence. Show grounded weight shifts, plausible limb positions, and secondary motion of garments, hair, or accessories.

## 4. Generate the image

Use the available image-generation/editing capability, not a text-only description, when the requested output is an image. Pass the user reference image(s) through the supported mechanism. Build a visual instruction describing identity anchors, panel arrangement, ordered camera angles, action beats, consistent materials, and output restrictions. Read `references/layout-and-motion.md` if more specificity is needed. Do not expose tool parameters to the user.

Mandatory visual constraints unless the user expressly overrides them:
- No text anywhere: no headings, labels, typography, numbers, letters, captions, watermark, signature, logos, symbols resembling writing, pseudo-text, or decorative lettering. Preserve source design motifs that are not writing.
- Neutral, seamless studio background; dark charcoal for dark cinematic realism when it provides sufficient separation, or light neutral for dark silhouettes if needed. Subtle, evenly spaced gutters are allowed; no ornamental frames, graphic overlays, arrows, diagrams, or motion trails by default.
- Consistent proportions, facial identity, outfit, accessory placement, materials, rendering style, and directional lighting. No duplicate panels substituted for missing angles.
- No cut-off feet, headgear, tails, hands, or props in full-body or action views. Close-up panels may intentionally crop.
- Prioritize readable silhouettes and sufficient panel size. If the requested density makes the sheet illegible, propose separate sheets only when appropriate, or reduce optional details before sacrificing core angles.

For a revision, use image editing with the original and latest references when available. Apply only the requested change and preserve accepted visual design. For example, removing text must not introduce an unrelated costume or character.

## 5. Visual quality control

Inspect the rendered result if the tool/runtime exposes it. Check that no text or pseudo-text appears; compare face and costume against the source; verify all required distinct directions, both profiles and back; check full-body framing, scale, limb anatomy, readable motion sequences, and lighting. Do not claim a check you could not perform.

If a visible critical failure can be corrected with available tools, regenerate or edit the affected sheet when supported and appropriate. Keep corrections targeted. If precise angles, identity, or motion continuity remain uncertain, do not certify pixel-perfect or 3D-accurate consistency. Never claim a future render is queued unless a supported tool actually performs that action.

## 6. Deliver

Return the requested visual output. When the user asks for images only, omit commentary, explanations, captions, and text after the generated image unless a material limitation must be disclosed. If the user also requests another artifact, such as a reusable skill, deliver that artifact separately. If image generation is unavailable, explain the limitation instead of pretending to have generated an image.
