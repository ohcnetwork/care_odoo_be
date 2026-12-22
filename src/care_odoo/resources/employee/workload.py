from collections import Counter
from datetime import date, datetime, time, timedelta

from care.emr.models.encounter import EncounterOrganization
from care.emr.models.organization import FacilityOrganization
from care.emr.resources.encounter.constants import StatusChoices
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from care_odoo.connector.connector import OdooConnector

OPEN = [StatusChoices.in_progress.value, StatusChoices.on_hold.value, StatusChoices.discharged.value]
NEVER_SEEN = [StatusChoices.planned.value, StatusChoices.cancelled.value, StatusChoices.entered_in_error.value]
BATCH = 500


def _day(value: str | None) -> date | None:
    moment = parse_datetime(value) if value else None
    if moment is None:
        return None
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment)
    return timezone.localtime(moment).date()


def patients_per_department(first: date, last: date) -> list[dict]:
    """
    How many patients each department had in its care on each day, for Odoo's staffing forecast.
    Days without patients are listed as 0, which also corrects a count sent before an encounter was cancelled.
    """
    since = timezone.make_aware(datetime.combine(first, time.min))
    links = (
        EncounterOrganization.objects.filter(
            Q(encounter__status__in=OPEN) | Q(encounter__modified_date__gte=since),
            encounter__deleted=False,
            organization__deleted=False,
        )
        .exclude(encounter__status__in=NEVER_SEEN)
        .values_list(
            "encounter_id",
            "organization__external_id",
            "encounter__patient_id",
            "encounter__status",
            "encounter__period",
            "encounter__created_date",
        )
        .distinct()
    )
    # One patient counts once, even with two encounters in a department
    seen = set()
    for _, department, patient, status, period, created in links.iterator():
        start = _day((period or {}).get("start")) or timezone.localtime(created).date()
        end = _day((period or {}).get("end")) or (last if status in OPEN else start)
        day = max(start, first)
        while day <= min(end, last):
            seen.add((str(department), day, patient))
            day += timedelta(days=1)
    counts = Counter((department, day) for department, day, _ in seen)
    days = [first + timedelta(days=number) for number in range((last - first).days + 1)]
    for department, created in FacilityOrganization.objects.values_list("external_id", "created_date"):
        for day in days:
            if timezone.localtime(created).date() <= day:
                counts.setdefault((str(department), day), 0)
    return [
        {"department": department, "date": day.isoformat(), "patients": patients}
        for (department, day), patients in sorted(counts.items())
    ]


def sync_workload_to_odoo_api(first: date, last: date) -> dict:
    """Send the counts. Sending a day again replaces it."""
    rows, result = patients_per_department(first, last), {"saved": 0, "skipped": 0}
    for start in range(0, len(rows), BATCH):
        response = OdooConnector.call_api("api/care/hr/workload", {"workload": rows[start : start + BATCH]})
        for key in result:
            result[key] += response.get(key, 0)
    return result
