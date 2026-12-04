"""Seeds the shared Edge Management configuration in the product's own format.

The console's GET and PUT /configuration read and save the same object. The first write records what was there so
removal can put it back if the configuration still matches what the seed wrote.
"""

import copy
import re
import time

from .apim import merge
from .common import REFUSED, SeedError, contains, created, forget, load, log, owned, record, seed_file, wait_until
from .gamma import UNSERVED, Gamma

SECTION = "edge"
KIND = "configuration"
ORDER = [KIND]
PATH = "/configuration"
INTERVAL = re.compile(r"P(?:(\d{1,19})D)?(?:T(?=\d)(?:(\d{1,19})H)?(?:(\d{1,19})M)?(?:(\d{1,19})S)?)?")


def normalize_interval(wanted):
    shadow = wanted.get("shadowAi")
    interval = shadow.get("reportInterval") if isinstance(shadow, dict) else None
    parsed = INTERVAL.fullmatch(interval) if isinstance(interval, str) else None
    if parsed and any(parsed.groups()):
        # Edge reads Java Duration, which writes PT120S back as PT2M.
        total = sum(int(part or 0) * scale for part, scale in zip(parsed.groups(), (86400, 3600, 60, 1)))
        hours, seconds = divmod(total, 3600)
        minutes, seconds = divmod(seconds, 60)
        canonical = "".join(f"{value}{unit}" for value, unit in ((hours, "H"), (minutes, "M"), (seconds, "S")) if value)
        shadow["reportInterval"] = "PT" + (canonical or "0S")


def configuration(api):
    answer = api.get(PATH, expect=(200, 404))
    return answer.json() if answer.status_code == 200 else None


def seed():
    path = seed_file("edge", "configuration.yaml")
    if not path:
        return
    api = Gamma().edge   # The route is served even when Gamma omits Edge from its module list.
    # Gamma's routes answer a moment after the management API is healthy: a 404 is no configuration once it lasts.
    patience, found = time.time() + UNSERVED, []

    def look():
        live = configuration(api)
        if live is None and time.time() < patience:
            raise SeedError(f"GET {PATH}: HTTP 404")
        found.append(live)
    wait_until(SECTION, "Edge Management", look, final=REFUSED)
    live = found[-1]
    wanted = merge(copy.deepcopy(live) or {}, load(path))
    normalize_interval(wanted)
    if contains(live, wanted):
        log(SECTION, "✓ Edge configuration up to date")
        return
    earlier = next(iter(owned(created(), SECTION, ORDER)), None)
    answer = api.put(PATH, json=wanted, what="Edge configuration")
    record(SECTION, KIND, "Edge configurations", "Edge configuration", KIND,
           before=earlier["before"] if earlier else live, wrote=answer.json() if answer.content else wanted)
    log(SECTION, "✓ Edge configuration saved and deployed")


def remove(records):
    mine = owned(records, SECTION, ORDER)
    if not mine:
        return
    gamma = Gamma()
    api = gamma.edge
    # A record means the seed wrote a configuration, and Edge serves no route that deletes one: a 404 is the route not
    # served yet, as Gamma's routes answer a moment after the management API is healthy.
    gamma.connect(SECTION, lambda: api.get(PATH), "Edge Management")
    for saved in mine:
        if configuration(api) != saved["wrote"]:
            log(SECTION, "! Edge configuration changed since the seed saved it: left as it is")
        elif saved["before"] is None:
            log(SECTION, "! Edge configuration stays in place: interception still points at the playground's APIs")
        else:
            api.put(PATH, json=saved["before"], what="Edge configuration")
            log(SECTION, "✓ Previous Edge configuration restored")
        forget(saved)
