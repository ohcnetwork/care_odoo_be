from django.http import HttpResponse
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from care_odoo.connector.connector import OdooConnector


class EmployeeViewSet(GenericViewSet):
    """What staff may see of their own HR record in Odoo. Nobody can ask for someone else's."""

    permission_classes = [IsAuthenticated]

    @action(detail=False, methods=["get"])
    def me(self, request):
        """Department, shifts, training, induction steps, forms and appraisal of the signed-in user."""
        endpoint = f"api/care/hr/self-service?x_care_id={request.user.external_id}"
        return Response(OdooConnector.call_api(endpoint, {}, "GET", log_response=False)["employee"])

    @action(detail=False, methods=["get"], url_path=r"me/payslip/(?P<slip_id>\d+)")
    def payslip(self, request, slip_id):
        """The signed-in user's own payslip, as a PDF."""
        endpoint = f"api/care/hr/payslip/{slip_id}?x_care_id={request.user.external_id}"
        response = HttpResponse(OdooConnector.download(endpoint), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="payslip-{slip_id}.pdf"'
        response["Cache-Control"] = "no-store"
        return response
