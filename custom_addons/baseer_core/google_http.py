from math import isfinite
from time import monotonic

from urllib3.util import Timeout

from odoo import _
from odoo.exceptions import UserError


class GoogleDashboardReadTimeout(UserError):
    pass


def google_read_timeout(context, request_timeout):
    deadline = context.get("_google_dashboard_read_deadline")
    if not isinstance(deadline, (int, float)) or not isfinite(deadline):
        return request_timeout
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise GoogleDashboardReadTimeout(_("Google dashboard refresh timed out."))
    limit = min(remaining, request_timeout)
    return Timeout(total=limit, connect=limit / 2, read=limit / 2)
