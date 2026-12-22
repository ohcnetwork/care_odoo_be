import logging
from functools import partial

from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from care.emr.models.charge_item_definition import ChargeItemDefinition
from care.emr.models.invoice import Invoice
from care.emr.models.organization import FacilityOrganizationUser, Organization
from care.emr.models.payment_reconciliation import PaymentReconciliation
from care.emr.models.product import Product
from care.emr.models.resource_category import ResourceCategory
from care.emr.models.supply_delivery import DeliveryOrder
from care.emr.resources.inventory.supply_delivery.delivery_order import (
    SupplyDeliveryOrderStatusOptions,
)
from care.emr.resources.invoice.spec import (
    INVOICE_CANCELLED_STATUS,
    InvoiceStatusOptions,
)
from care.emr.resources.organization.spec import OrganizationTypeChoices
from care.emr.resources.payment_reconciliation.spec import (
    PaymentReconciliationStatusOptions,
    PaymentReconciliationTypeOptions,
)
from care.emr.resources.resource_category.spec import (
    ResourceCategoryResourceTypeOptions,
)
from care.users.models import User
from care_odoo.resources.account_move.delivery_order import OdooDeliveryOrderResource
from care_odoo.resources.account_move.invoice import OdooInvoiceResource
from care_odoo.resources.account_move_payment.payment import OdooPaymentResource
from care_odoo.resources.product_category.category import OdooCategoryResource
from care_odoo.resources.product_product.resource import OdooProductProductResource
from care_odoo.resources.res_partner.resource import OdooPartnerResource
from care_odoo.resources.res_user.resource import OdooUserResource
from care_odoo.settings import plugin_settings
from care_odoo.tasks import sync_employee, verify_invoice_exists_or_cleanup, verify_payment_exists_or_cleanup

logger = logging.getLogger(__name__)


@receiver(post_save, sender=User)
def sync_user_to_odoo(sender, instance, created, **kwargs):
    """
    Signal handler to sync user to Odoo when created or updated.
    """
    odoo_user = OdooUserResource()
    odoo_user.sync_user_to_odoo_api(instance)


@receiver(post_delete, sender=User)
def sync_user_delete_to_odoo(sender, instance, **kwargs):
    """
    Signal handler to archive a user in Odoo when it is hard-deleted from Care.

    Users that have never logged in are hard-deleted (see Care's
    UserViewSet.perform_destroy), which only fires post_delete and not
    post_save. Mark the in-memory instance as deleted so the linked partner is
    synced to Odoo with a retired status.
    """
    instance.deleted = True
    odoo_user = OdooUserResource()
    odoo_user.sync_user_to_odoo_api(instance)


def queue_employee_sync(user):
    """Staff records go to Odoo in the background, so an Odoo that is down never stops work in Care."""
    if plugin_settings.CARE_ODOO_HR_SYNC and not user.is_service_account:
        name = OdooUserResource().get_full_name(user)
        transaction.on_commit(partial(sync_employee.delay, str(user.external_id), name))


# Care saves these on every sign-in or permission change. They say nothing about the employee
NOT_ABOUT_STAFF = {
    "last_login",
    "password",
    "cached_role_orgs",
    "role_org_ids",
    "preferences",
    "mfa_settings",
    "totp_secret",
}


@receiver(post_save, sender=User)
def sync_user_employee_to_odoo(sender, instance, update_fields=None, **kwargs):
    if not update_fields or set(update_fields) - NOT_ABOUT_STAFF:
        queue_employee_sync(instance)


@receiver(post_delete, sender=User)
def retire_user_employee_in_odoo(sender, instance, **kwargs):
    queue_employee_sync(instance)


@receiver([post_save, post_delete], sender=FacilityOrganizationUser)
def sync_department_change_to_odoo(sender, instance, **kwargs):
    """A user joined, left or changed role in a department. The first department makes them an employee."""
    queue_employee_sync(instance.user)


@receiver(pre_save, sender=Invoice)
def capture_previous_status(sender, instance, **kwargs):
    """
    Capture the previous status and locked values before save to access them in post_save signal.
    """
    if instance.pk:
        old_instance = Invoice.objects.get(pk=instance.pk)
        instance._previous_status = old_instance.status
        instance._previous_locked = old_instance.locked
    else:
        instance._previous_status = None
        instance._previous_locked = None


@receiver(post_save, sender=Invoice)
def save_fields_before_update(sender, instance, raw, using, update_fields, **kwargs):
    """
    Signal handler to sync invoice to Odoo when status changes.

    After successfully creating an invoice in Odoo, schedules a cleanup task
    to verify the invoice exists in Care DB after the transaction completes.
    If the Care transaction rolls back, the cleanup task will cancel the
    orphaned invoice in Odoo.
    """
    # Skip sync if only 'number' field is being updated
    if update_fields and update_fields == {"number"}:
        return

    # Skip sync if locked field changed (lock/unlock action)
    if instance._previous_locked is not None and instance.locked != instance._previous_locked:
        return

    # Skip sync if the record is being soft-deleted
    if instance.deleted:
        return

    # Access previous status if needed: getattr(instance, "_previous_status", None)
    # current_status = instance.status

    if instance.status in [
        InvoiceStatusOptions.issued.value,
    ]:
        # Schedule cleanup task to verify invoice exists after transaction completes
        # The task runs after a delay to give the transaction time to commit or rollback
        # If the transaction rolled back, this task will clean up the orphaned Odoo invoice
        cleanup_delay = plugin_settings.CARE_ODOO_CLEANUP_DELAY_SECONDS
        logger.info(
            "Scheduling invoice cleanup verification task for %s in %d seconds",
            instance.external_id,
            cleanup_delay,
        )
        verify_invoice_exists_or_cleanup.apply_async(
            args=[str(instance.external_id)],
            countdown=cleanup_delay,
        )
        odoo_integration = OdooInvoiceResource()
        odoo_integration.sync_invoice_to_odoo_api(instance.external_id)
    elif instance.status in INVOICE_CANCELLED_STATUS and instance._previous_status in [
        InvoiceStatusOptions.issued.value,
        InvoiceStatusOptions.balanced.value,
    ]:
        odoo_integration = OdooInvoiceResource()
        odoo_integration.sync_invoice_return_to_odoo_api(instance.external_id)


@receiver(post_save, sender=PaymentReconciliation)
def sync_payment_to_odoo(sender, instance, created, **kwargs):
    """
    Signal handler to sync payment reconciliation to Odoo when created.

    After successfully creating a payment in Odoo, schedules a cleanup task
    to verify the payment exists in Care DB after the transaction completes.
    If the Care transaction rolls back, the cleanup task will cancel the
    orphaned payment in Odoo.
    """
    # Skip sync if the record is being soft-deleted
    if instance.deleted or instance.reconciliation_type == PaymentReconciliationTypeOptions.adjustment.value:
        return

    if instance.status == PaymentReconciliationStatusOptions.active.value:
        # Schedule cleanup task to verify payment exists after transaction completes
        # The task runs after a delay to give the transaction time to commit or rollback
        # If the transaction rolled back, this task will clean up the orphaned Odoo payment
        cleanup_delay = plugin_settings.CARE_ODOO_CLEANUP_DELAY_SECONDS
        logger.info(
            "Scheduling payment cleanup verification task for %s in %d seconds",
            instance.external_id,
            cleanup_delay,
        )
        verify_payment_exists_or_cleanup.apply_async(
            args=[str(instance.external_id)],
            countdown=cleanup_delay,
        )

        odoo_payment = OdooPaymentResource()
        odoo_payment.sync_payment_to_odoo_api(instance.external_id)
    elif instance.status in [
        PaymentReconciliationStatusOptions.cancelled.value,
        PaymentReconciliationStatusOptions.entered_in_error.value,
    ]:
        odoo_payment = OdooPaymentResource()
        odoo_payment.sync_payment_cancel_to_odoo_api(instance.external_id)


@receiver(post_save, sender=ChargeItemDefinition)
def sync_charge_item_definition_to_odoo(sender, instance, created, **kwargs):
    """
    Signal handler to sync charge item definition to Odoo as a product when created or updated.
    """
    odoo_product = OdooProductProductResource()
    odoo_product.sync_product_to_odoo_api(instance)


@receiver(post_save, sender=ResourceCategory)
def sync_resource_category_to_odoo(sender, instance, created, **kwargs):
    """
    Signal handler to sync resource category to Odoo when created or updated.
    """
    if instance.resource_type == ResourceCategoryResourceTypeOptions.charge_item_definition.value:
        odoo_category = OdooCategoryResource()
        odoo_category.sync_category_to_odoo_api(instance)


@receiver(post_save, sender=Organization)
def sync_organization_to_odoo(sender, instance, created, **kwargs):
    """
    Signal handler to sync organization to Odoo as a partner when org_type is product_supplier.
    """
    if instance.org_type == OrganizationTypeChoices.product_supplier.value:
        odoo_partner = OdooPartnerResource()
        odoo_partner.sync_partner_to_odoo_api(instance)


@receiver(pre_save, sender=DeliveryOrder)
def capture_delivery_order_previous_status(sender, instance, **kwargs):
    """
    Capture the previous status before save to access it in the post_save signal.
    """
    if instance.pk:
        instance._previous_status = (
            DeliveryOrder.objects.filter(pk=instance.pk).values_list("status", flat=True).first()
        )
    else:
        instance._previous_status = None


@receiver(post_save, sender=DeliveryOrder)
def sync_delivery_order_to_odoo(sender, instance, created, **kwargs):
    """
    Signal handler to keep a delivery order's vendor bill in Odoo in line with the order's status.

    Completing the order creates the bill, or updates it when the order was moved back to draft to add items.
    Cancelling the order cancels the bill. Odoo refuses to change a posted bill, which blocks the status change.
    Ignores delivery orders with a patient relation (patient-specific deliveries) or an origin (internal transfers).
    """
    previous_status = getattr(instance, "_previous_status", None)
    # Skip saves that don't change the status, e.g. a later edit or the GRN number saved back as its name
    if previous_status == instance.status or instance.origin or instance.patient:
        return

    odoo_delivery_order = OdooDeliveryOrderResource()
    if instance.status == SupplyDeliveryOrderStatusOptions.completed.value:
        odoo_delivery_order.sync_delivery_order_to_odoo_api(instance.external_id)
        # The GRN number is saved as the name on a separate copy of the order, so reload it here
        instance.refresh_from_db(fields=["name"])
    elif instance.status in [
        SupplyDeliveryOrderStatusOptions.abandoned.value,
        SupplyDeliveryOrderStatusOptions.entered_in_error.value,
    ]:
        # A draft order may have been completed before, so Odoo is asked even then
        odoo_delivery_order.sync_delivery_order_cancel_to_odoo_api(instance.external_id, instance.status)
    elif previous_status == SupplyDeliveryOrderStatusOptions.completed.value:
        odoo_delivery_order.sync_delivery_order_reopen_to_odoo_api(instance.external_id)


@receiver(post_save, sender=Product)
def sync_product_to_odoo(sender, instance, created, **kwargs):
    """
    Signal handler to sync product to Odoo when it has a charge item definition.
    """
    odoo_product = OdooProductProductResource()
    odoo_product.sync_product_from_product_model(instance)
