"""Run the training-room card handover task card end to end.

Run with::

    PYTHONPATH=/workspace python3 examples/training_handover.py

The output is the auditable shift report: selected shared-counter service,
recovered missing card, per-table counts, actual issue/answer/return times,
blocked correction and seat-move cases, sealed-cabinet comparison, and the
new-week normal class trace.
"""

from privacy_desk.training_brief import run_training_brief


def main() -> None:
    brief = run_training_brief()
    print(brief.render())


if __name__ == "__main__":
    main()
