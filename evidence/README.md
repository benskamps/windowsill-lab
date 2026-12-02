# evidence — the bytes a milestone was derived from

A receipt says what was measured. This directory holds **what it was measured
from**, so anyone who clones the repo can re-derive the number rather than
trusting the receipt that reports it.

`check_a02` looks here when the box's own cache is absent, which is the case on
every CI runner and every fresh clone. Both copies are pinned by SHA-256 in the
receipt, so a committed file that has drifted grades `False` rather than
quietly passing.

## Why this exists

A02 was promoted on 2026-08-24 and CI immediately failed it — not because the
science was wrong, but because the six TESS light curves it folded live on the
box that downloaded them. The estate had already met this shape twice (A05, A07)
and answered it with "cannot re-derive on this box is not evidence against the
run", which is true and was enough while neither was promoted. A02 was the first
green milestone whose check needed bytes nobody else had.

Ben's call: commit them. **11.6 MB buys independent verifiability of a promoted
result, and this lab's entire claim is that its numbers can be checked by
someone who does not trust it.**

## What does NOT belong here

Not every run's inputs. A05's hunts reference dozens of light curves per slice
and would put gigabytes in a public repo to no benefit, because A05's claim is a
*measured false-alarm rate*, not a re-derivable constant. The rule is narrow:

> **Evidence is committed when a PROMOTED milestone's checker cannot otherwise
> re-derive its headline number.** Everything else stays in the box-local cache
> and grades `needs-evidence` off-box, which is honest and costs nothing.

## Contents

* `a02/` — six TESS SPOC light curves (2 MB each) and six AAVSO VSX records
  (~5 KB each), one pair per star in the graded sample.
* `a02/8737781a3ae9/` — the Windows box's copy of the AE UMa sector-21 light
  curve. MAST served it different bytes than the Linux box under the same
  filename; the A02 receipts from 2026-09-06 and 2026-09-09 pin this copy.
* `a07/` — the four JPL Horizons hourly vector tables (Io, Europa, Ganymede,
  Callisto; 2026-01-01 to 2026-05-01, ~567 KB each) pinned by the A07 receipts.
* `a07/<sha12>/` — the Linux box's copies of the same four tables (#207). They
  differ from the top-level copies only in the Horizons fetch-date header line,
  and the receipts from 2026-08-30, 2026-09-03 and 2026-12-01 pin these bytes.

## How bytes get here now

Robots no longer leave this to a human. After `lab verify` passes and before
staging, the campaign (`scripts/campaign.sh`) and the generated nightly runners
call `lab carry-evidence --stage` (`src/lab/evidence.py`): for every new or
changed report it lists the inputs `checks._evidence_path` will look up, and for
any pin with no byte-matching copy here it copies the box's cached file to
`<m>/<sha256[:12]>/<name>` and stages it in the same commit as the receipt. It
never overwrites, never copies bytes that miss the pin, refuses files over
10 MiB, and copies nothing at all if any pin is refused — in which case the pass
is withheld rather than publishing a receipt CI cannot re-derive.

`tests/test_evidence.py` is the CI half: every committed A02/A07 pin must have a
byte-matching copy here, so a gap fails the commit that introduces it.
