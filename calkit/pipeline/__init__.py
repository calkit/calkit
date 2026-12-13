"""Functionality related to pipelines."""

from collections.abc import Iterable

from .core import *  # noqa: F403
from .core import (
    DETECT_INPUTS_SUFFIX,
    HASH_INPUTS_INFIX,
    RECORD_OUTPUTS_INFIX,
    get_item_stage_name,
)


# TODO: Move next to DETECT_INPUTS_SUFFIX in core.py
def get_generated_stage_parent(
    stage_name: str, stage_names: Iterable[str] = ()
) -> str | None:
    """Return the name of the stage compiling made a stage for, or None if
    it made none, e.g., ``S`` for ``S/detect-inputs``.

    One made for an item, e.g., ``S/outputs/<item>``, is the item's
    ``S@<item>`` among ``stage_names``, or else ``S``, since its name is
    made from the item's with some characters replaced.
    """
    if stage_name.endswith(DETECT_INPUTS_SUFFIX):
        return stage_name.removesuffix(DETECT_INPUTS_SUFFIX) or None
    for infix in (HASH_INPUTS_INFIX, RECORD_OUTPUTS_INFIX):
        parent, sep, item = stage_name.rpartition(infix)
        if not sep or not parent or not item or "/" in item or "@" in item:
            continue
        for name in stage_names:
            if name.startswith(parent + "@") and (
                get_item_stage_name(parent, infix, name[len(parent) + 1 :])
                == stage_name
            ):
                return name
        return parent
    return None
