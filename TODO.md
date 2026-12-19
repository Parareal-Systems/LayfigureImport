# To do in Layfigure Import

## Open

- **Files holding several figures** went through synthetic checks only: no such file is in the libraries at hand.
- **Character conversion is checked on Genesis 8 Female only.** Genesis 1 / 2 / 3 and male characters are untested.
- **HD morphs (.dhdm), bone-only dials and geografts** of a character are reported as not carried over, not
  converted.
- **Auto-conversion reads every library root.** `refit` and `characters` without a list walk `People/` of the
  base libraries too, and write what they convert into the library being imported into.

- **Loose models: `.obj` only.** `.fbx` / `.glb` exports are not read, a converted prop has no thumbnail, the
  product keeps the archive's file name, and a model's real size is a guess (`--model-scale`, default metres).

- **Generated humanoids (`humanoid`).** Open: A-pose models keep holes where a hand was cut from a coat or
  cloak, and take about 5 minutes; bulky armour defeats the fit; sheets of several figures are not split; a hood
  is split at the neck between the hair piece and the top; a high collar that touches the hair goes into the hair
  piece; hair and beards are ragged where they meet the painted skin; Genesis 9's forehead can be a little wider
  than the model's at a temple and show at the hairline corner; Genesis 9's neck is not shaped to the model's; the painted face has no eyes and only the colour map is
  carried; the skin tone is one flat colour off the face. Not opened in DAZ Studio. The loose-model importer
  still assumes Y is up (a Z-up export lies on its back as a prop).

- **Conversions since the move beside Layfigure.** The unit tests pass, but `refit`, `characters`, `poser` and
  `humanoid` have not been run in Blender since.

## Investigate

https://www.renderhub.com/after-choices/ac-skin-lab-for-genesis-9
https://www.renderhub.com/after-choices/ac-micro-skin-detailor-for-genesis-9