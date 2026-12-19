# Generated humanoids to Genesis 9: what was tried

Notes from building the `humanoid` command (`layfigure_import/convert/humanoid_g9.py`). They record
what worked, what failed and why, so the failures are not tried again. The models were characters
from a 3D generator (Meshy): single fused meshes of 0.4 to 3 million triangles with one colour map.

## What the input is really like

- **One surface.** Body, hair, cloth and jewellery are fused. Anything that touches is joined: a
  hand hanging against a coat shares faces with the coat.
- **No skeleton, no parts, no unit.** Heights come out as about 1.2 or 1.9 file units whatever the
  character. The command scales every model to Genesis 9's height.
- **Up axis varies by export.** Textured `.obj` exports were Y up; a part-segmented `.obj` export
  was Z up, 120 units tall. `.glb` is Y up by definition.
- **A "part-segmentation" export has no texture and no UVs**, only a flat colour per part, and its
  parts follow the sculpt (upper armour with both arms; coat with belt and trousers), not garments.
  It has a different topology from the textured export of the same model.
- **Sheets.** Some models are several small posed figures in one mesh. The pieces separate cleanly
  by gaps along X, and each figure can be two connected components (upper and lower body).
- **Every vertex on a seam of the UV map is there twice**, once per side, in a textured export.
  Thinned and skinned as they come, the two sides part: every "crack" in the first results was a
  seam. Welding vertices at the same place on loading (UVs stay per face corner) removed them all.
- **The face is small.** On a 200,000-polygon copy of a 400,000-polygon character the face has
  about 2,500 vertices: too few to shape a head from. The head morph uses the full-resolution head.

## Finding the pose (fit)

Posing the Genesis 9 body inside the model joint by joint, hips outward, with a rigid fit about each
joint from a spread of starting rotations.

- **Nearest surface point with a normal check works**, on bare and on clothed figures: about 10
  seconds, 0.3 to 3 cm per joint.
- **A price per degree of turning and a limit per joint are needed for clothed figures.** Without
  them an arm inside a big pauldron flips up into it, because everything in there is "near".
  The same price loses a strongly bent arm on a posed bare figure (hand on chest), which the
  unpriced version found. One setting does not serve both; the command uses the priced one,
  for A-pose and T-pose models.
- **Matching along rays from the body's normals failed.** The idea was that a limb would centre
  itself in a sleeve. Instead limbs drift outward to reach the shell: legs bow, arms spread.
- **The collar bone must turn little.** Left free (up to 40 degrees), the fit had it take 19 degrees of
  a T-pose's lift, fitting no worse. But the top of the shoulder rides mostly on the collar bone (60 %
  of the weight on a suit's shoulder), so the un-pose swung a jacket's pads down 4.5 cm at the
  shoulder point, below Genesis 9's own shoulder: square shoulders came out sloping from the neck.
  Held to 10 degrees, the outline of the shoulder stays within 2 cm of the model's. Grey renders did
  not show the difference; the outline measured along the shoulder did.
- Two other ideas for the same shoulders changed nothing that showed: placing the clothing by the
  body's surface instead of undoing the bone blend (it moved the shoulders 0.1 cm on average), and
  handing the upper arm's weight on top of the shoulder to the collar bone (0.4 cm at most).
- **Bulky armour stays hard.** A thin body in a thick shell has little to hold on to.
- **The head's turn is unreliable** (hair is part of the surface): it was off by 19 degrees on a
  model that looks straight ahead. Facial landmarks correct it afterwards.

## Skin weights (bind)

- **Weights from the nearest point of the fitted body, on their own, fail badly**: a coat beside a
  hand takes the hand's weights and stretches into a web when the arm lifts.
- **Trusted seeds plus a fill along the surface** is the fix that worked: keep nearest-body weights
  only where the model is within 5 cm of that body part and faces the same way (57 to 76 % of the
  vertices), and spread them over the rest along the model's own edges.
- **That still leaves webs where hand and coat are fused**, because the joining faces themselves
  stretch. The surface beside a forearm or hand has to be barred from that arm's bones and the
  faces between the two deleted. Which surface is "beside":
  - *Not trusted to be the arm* (far from it or facing away) was the first rule, and wrong: it
    also bars a loose sleeve from its own arm and cut 4,400 faces out of a T-pose suit.
  - *Much more solid behind it than an arm has* (a ray inward goes through 30 cm of trunk, not
    8 cm of forearm) is right for a coat over the hip, and leaves sleeves alone.
  - A cloak is as thin as an arm, so that test misses it. What catches it: bind, un-pose, and look
    for triangles the un-pose stretched to more than twice their size where an arm's weights
    reach. Bar those from the arm, cut, bind again (two more passes); whatever is still stretched
    threefold is deleted. This removed the sheets between hands and cloak on the A-pose models
    and finds nothing on a T-pose one.
- Fragments the fill cannot reach must copy the nearest *other* surface; given the nearest body
  part they go straight back to the hand. A vertex barred from everything near it needs a last
  resort, or it ends with no weights at all.
- No sparse solver is available in Blender's Python (no scipy): the fill is neighbour averaging
  with `np.add.reduceat` over edges sorted by vertex, about 60 seconds for 100,000 vertices, and each extra pass costs that again.

## Un-posing

Inverting, per vertex, the blend of the fitted bone matrices gives the model in Genesis 9's rest
pose directly, and the weights used for it are the final Genesis 9 weights. A vertex with no
weights makes the matrix singular: every vertex must end with some.

## Splitting head, hands and clothing

The face colour, read from the texture at the front of the head and grown over the surface while it
holds, separates skin from cloth well enough to find the head and the hands. Gloves stay with the
clothing, which is right. Without a texture there is nothing to tell skin from cloth.

- **Colour alone cannot sort the head.** Leather is skin-coloured (a tan hood counted as skin and was
  dropped, leaving shreds as a "hair" piece); hoods and collars carry painted shadows (dark scraps
  left on the scalp); lit brown hair at the temples passes for skin (holes in the hair); the neck
  skin and a collar meet in a jagged line. Every fix by colour moved the failure somewhere else.
- **What works: sort the head by its shape, after the head morph.** With Genesis 9 given the model's
  face and the model's head straightened onto it, measure how far each vertex of the head stands off
  Genesis 9's head:
  - near the facial points (within 1 cm), anything within 0.8 cm is skin: brows, beard, eyes, lips;
  - elsewhere, skin-coloured surface within 1.2 cm (3 cm on the neck, which nothing shapes to the
    model's) is skin, unless its colour is nearer the hair's than the skin's, or it is a small
    island away from the face (light strands of hair);
  - the rest stands off the head. What the head bone carries is hair or headwear; what is at the
    neck and joins the clothing is clothing. Hood, goggles and hair came out whole on all models.
- **Decide per vertex, not per piece.** "A piece joined to the clothing is part of it" sent the
  suit's hair to the jacket (it touches the collar at the back) - and a piece-level rule could not
  separate a high collar's top from the hair it touches either.
- **Hair inside Genesis 9's head is not skin.** Genesis 9's skull is wider at the temples; that hair
  is kept and lifted clear when the piece is written.
- A face zone of 2 cm round the facial points reached into the hair at the temple; 1 cm does not.
- Smoothing the hair/skin border by majority changed nothing visible: the ragged look at a beard or
  a hairline is the tufts themselves. Smoothing triangle labels does help at a collar's edge.
- Nails and the dark between fingers are not skin-coloured and came out as spiky scraps of
  "clothing" at the fingertips: small pieces that follow the hand bones go with the hands.

## Garments

Top, bottom and shoes are parts of one surface. Growing patches that stop at sharp folds or
colour edges does not work: between single triangles nothing folds sharply on a generated mesh
(a hem is a rounded step a centimetre wide), so the whole outfit is one patch at any threshold.

What works: a triangle is in a *crevice* if a short ray (4 cm), tilted 60 degrees off its normal in
any of six directions, hits the surface again. That marks a band under every hem. Then grow from
three places that are sure by their bones (chest and arms, thighs, feet), where crossing a
crevice or a colour edge costs a great deal, and keep two garments apart only if most of the
border found between them lies on such lines. A shoe needs a penalty for climbing a leg, since
a trouser leg resting on the shoe leaves a gap in the line at the front.

On the suit this gives jacket with shirt and tie, trousers, shoes; on a long coat with a belt
the coat's skirt goes with the bottom, cut at the belt.

## Head morph

Three attempts without landmarks all produced a distorted face while reporting a gap under 0.1 cm:
the surfaces coincided but the wrong parts of the face were matched.

- Scale-and-rotate fit of the face, then nearest-point shaping: flattened profile, twisted neck.
- Per-axis proportions from matched points: depth is not determined by a face seen from the front,
  and the profile collapsed.
- Profile landmarks (nose tip, bridge, chin from the mid line): depend on the head being straight,
  which it was not, and extrapolating their stretch above the bridge elongated the skull.

What works: render both heads from the front, find the same 478 facial points on each (MediaPipe
Face Landmarker), cast them onto the meshes. About 400 land on both. A rigid fit of the two point
sets straightens the head; the points then carry Genesis 9's face.

- **MediaPipe finds a face on an untextured, flat-coloured Genesis 9 head** (no eyes in the
  sockets), lit by two suns in Eevee.
- **A thin-plate warp through the points blows up away from them** (275 cm at the back of the
  head: the points are nearly coplanar). A blend of the points' displacements by nearness, fading to
  their mean away from the face, is stable.
- **The hair must be straightened with the head**, or it sits askew on the morphed head.
- The result carries proportions and features, moving the face by about a centimetre. It is not a
  likeness in every detail; the painted face is what makes it one.

## Painting the face

With the head morph on, the two faces coincide to a few millimetres, so the model's face can be
baked straight onto the map of Genesis 9's Head surface (Cycles, emission, selected to active).

- **What to bake is what of the model's head lies on Genesis 9's** (the skin found by shape, above).
  Baking "the skin" by colour brought a white line of collar onto the neck, hairline strands onto the
  temples and, on the hooded model, the hood onto the scalp; baking only what lay among the facial
  points painted goggles onto a forehead.
- The rest of the map is one skin tone: the middle colour of what was painted. The middle colour
  of the skin mask was brown on the model with the leather hood.
- The paint fades into the tone over the last pixels; texels at the rim that are far from the
  tone are dropped first.
- Painted eyes are lost: Genesis 9's eyes are a separate figure in that place.

## The model's build

Genesis 9's base build is broader than a slim generated character: the body shows through the
clothes at shoulders, hips and shins, and its toes stick out of the shoes.

- Lifting the clothing off the body along the body's normals (a quarter of the outfit's vertices,
  up to 3 cm) covers it, but the suit is then visibly fuller than the model's.
- The other half: a Genesis 9 morph that sinks the body under the clothes as the model wears
  them, and in each piece a morph under the same id from its lifted shape back to the model's.
  A fitted item's own morph of the figure morph's id is used in place of following the surface,
  so the piece fits both ways. Body vertices whose nearest point of the clothing is its rim are
  beside the garment, not under it, and must be left alone (wrists, neck).

## Meshy's own rigging, for reference

Not used. It needs one humanoid of at most 300,000 faces as a `.glb` facing +Z, given as a public
URL or a data URI, and works best from a T-pose. A decimated figure is too large to pass through a
tool call as a data URI.

## Checking a result

`tools/preview_humanoid.py` reads the written files back through the DSON reader, applies the
converted morphs to Genesis 9 and each piece's own morph with them, puts the skin tone and the
painted face on, bends the figure and renders rest and bent poses (`--plain`: on the base shape,
without the morphs; `--pieces`: each piece a flat colour, to see where the split falls; `--close`:
the shoulders close, at rest, bent and from 35 degrees). Reading gap numbers was never enough:
every failure above looked fine in numbers and wrong in a picture. The drooping shoulders were the
exception the other way: the close pictures looked plausible and the outline numbers found it.

`tools/humanoid_dev.py` keeps the fit and bind of a model in a cache beside the output, so a change
to the un-pose, split, garments, head or writing shows in about a minute instead of two to five;
`--fresh`
after changing the load, fit or bind.
