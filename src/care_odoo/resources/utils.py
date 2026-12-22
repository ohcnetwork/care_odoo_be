"""
Utility functions for extracting price components from charge items and charge item definitions.
"""

from datetime import date, datetime
from typing import Any

from care.emr.models.charge_item import ChargeItem
from django.utils import timezone
from care.emr.models.charge_item_definition import ChargeItemDefinition
from care.emr.resources.common.monetary_component import MonetaryComponentType
from rest_framework.exceptions import ValidationError

from care_odoo.resources.account_move.spec import (
    DiscountGroup,
    DiscountType,
    InvoiceDiscounts,
)


def get_base_price_from_components(price_components: list | None) -> str:
    """
    Extract base price from price components.

    Args:
        price_components: List of price component dictionaries, or None

    Returns:
        Base price as string, "0" if not found or None
    """
    if not price_components:
        return "0"
    for item in price_components:
        if item.get("monetary_component_type") == MonetaryComponentType.base.value:
            return item.get("amount", "0")
    return "0"


def get_base_price_from_charge_item(charge_item: ChargeItem | None, raise_if_not_found: bool = False) -> str:
    """
    Extract base price from charge item's unit price components.

    Args:
        charge_item: ChargeItem instance, or None
        raise_if_not_found: If True, raise exception when base price not found

    Returns:
        Base price as string, "0" if not found (unless raise_if_not_found=True)
    """
    if not charge_item:
        return "0"
    price = get_base_price_from_components(charge_item.unit_price_components)
    if raise_if_not_found and price == "0":
        raise Exception("Base price not found")
    return price


def get_base_price_from_definition(charge_item_definition: ChargeItemDefinition | None) -> str:
    """
    Extract base price from charge item definition's price components.

    Args:
        charge_item_definition: ChargeItemDefinition instance, or None

    Returns:
        Base price as string, "0" if not found or None
    """
    if not charge_item_definition:
        return "0"
    return get_base_price_from_components(charge_item_definition.price_components)


def get_purchase_price_from_components(price_components: list | None) -> str:
    """
    Extract purchase price from price components.

    Args:
        price_components: List of price component dictionaries, or None

    Returns:
        Purchase price as string, "0" if not found or None
    """
    if not price_components:
        return "0"
    for item in price_components:
        if (
            item.get("monetary_component_type") == MonetaryComponentType.informational.value
            and item.get("code", {}).get("code") == "purchase_price"
        ):
            return item.get("amount", "0")
    return "0"


def get_purchase_price_from_charge_item(charge_item: ChargeItem | None) -> str:
    """
    Extract purchase price from charge item's unit price components.

    Args:
        charge_item: ChargeItem instance, or None

    Returns:
        Purchase price as string, "0" if not found or None
    """
    if not charge_item:
        return "0"
    return get_purchase_price_from_components(charge_item.unit_price_components)


def get_purchase_price_from_definition(charge_item_definition: ChargeItemDefinition | None) -> str:
    """
    Extract purchase price from charge item definition's price components.

    Args:
        charge_item_definition: ChargeItemDefinition instance, or None

    Returns:
        Purchase price as string, "0" if not found or None
    """
    if not charge_item_definition:
        return "0"
    return get_purchase_price_from_components(charge_item_definition.price_components)


def get_mrp_from_components(price_components: list | None) -> str:
    """
    Extract MRP from price components.

    Args:
        price_components: List of price component dictionaries, or None

    Returns:
        MRP as string, "0" if not found or None
    """
    if not price_components:
        return "0"
    for item in price_components:
        if (
            item.get("monetary_component_type") == MonetaryComponentType.informational.value
            and item.get("code", {}).get("code") == "mrp"
        ):
            return item.get("amount", "0")
    return "0"


def get_mrp_from_charge_item(charge_item: ChargeItem | None) -> str:
    """
    Extract MRP from charge item's unit price components.

    Args:
        charge_item: ChargeItem instance, or None

    Returns:
        MRP as string, "0" if not found or None
    """
    if not charge_item:
        return "0"
    return get_mrp_from_components(charge_item.unit_price_components)


def get_mrp_from_definition(charge_item_definition: ChargeItemDefinition | None) -> str:
    """
    Extract MRP from charge item definition's price components.

    Args:
        charge_item_definition: ChargeItemDefinition instance, or None

    Returns:
        MRP as string, "0" if not found or None
    """
    if not charge_item_definition:
        return "0"
    return get_mrp_from_components(charge_item_definition.price_components)


def get_taxes_from_components(price_components: list | None) -> list:
    """
    Extract taxes from price components.

    Args:
        price_components: List of price component dictionaries, or None

    Returns:
        List of tax component dictionaries (empty list if None or not found)
    """
    taxes = []
    if not price_components:
        return taxes
    for item in price_components:
        if item.get("monetary_component_type") == MonetaryComponentType.tax.value:
            taxes.append(item)
    return taxes


def get_taxes_from_definition(charge_item_definition: ChargeItemDefinition | None) -> list:
    """
    Extract taxes from charge item definition's price components.

    Args:
        charge_item_definition: ChargeItemDefinition instance, or None

    Returns:
        List of tax component dictionaries (empty list if None or not found)
    """
    if not charge_item_definition:
        return []
    return get_taxes_from_components(charge_item_definition.price_components)


def get_all_discounts(charge_item: ChargeItem) -> list[InvoiceDiscounts] | None:
    """
    Extract the discounts applied to a charge item.

    unit_price_components lists every discount the item is eligible for, but Care only
    applies the ones its discount_configuration allows (max_applicable, picked by
    applicability_order). Only applied discounts are copied to total_price_components,
    so eligible discounts missing from it are skipped.

    Args:
        charge_item: ChargeItem instance

    Returns:
        List of InvoiceDiscounts if any discount was applied, None otherwise
    """
    if not charge_item or not charge_item.unit_price_components:
        return None

    # Find all discounts in unit_price_components
    unit_discounts = []
    for component in charge_item.unit_price_components:
        if component.get("monetary_component_type") == MonetaryComponentType.discount.value:
            unit_discounts.append(component)

    if not unit_discounts:
        return None

    discounts = []
    for unit_discount in unit_discounts:
        code = unit_discount.get("code") or {}
        discount_name = code.get("display") or code.get("code")
        discount_code = code.get("code")

        # Create discount group. Care allows discounts without a code, and Odoo needs a group for its reports
        if discount_code:
            discount_group = DiscountGroup(x_care_id=discount_code, name=discount_name)
        else:
            discount_name = "Other discount"
            discount_group = DiscountGroup(x_care_id="other", name=discount_name)

        # Get discount type and rate from unit_price_components
        if unit_discount.get("factor") is not None:
            discount_type = DiscountType.factor
            rate = float(unit_discount.get("factor", 0.0))
        else:
            discount_type = DiscountType.amount
            rate = float(unit_discount.get("amount", 0.0))

        # Get discount amount from total_price_components
        disc_amt = None
        if charge_item.total_price_components:
            for component in charge_item.total_price_components:
                if (
                    component.get("monetary_component_type") == MonetaryComponentType.discount.value
                    and (component.get("code") or {}).get("code") == discount_code
                ):
                    disc_amt = float(component.get("amount", 0.0))
                    break

        # Missing from total_price_components: the discount configuration didn't apply it
        if disc_amt is None:
            continue

        discounts.append(
            InvoiceDiscounts(
                name=discount_name,
                discount_group=discount_group,
                discount_type=discount_type,
                rate=rate,
                disc_amt=disc_amt,
            )
        )

    return discounts if discounts else None


def format_name(user, hide_prefix_suffix: bool = False) -> str:
    """
    Format a user's full name from their name components.

    Args:
        user: User object with first_name, last_name, prefix, suffix, username attributes
        hide_prefix_suffix: If True, excludes prefix and suffix from the formatted name

    Returns:
        Formatted name string, or username if no name parts, or "-" if nothing available
    """
    if not user:
        return "-"

    name_parts = [
        None if hide_prefix_suffix else getattr(user, "prefix", None),
        getattr(user, "first_name", None),
        getattr(user, "last_name", None),
        None if hide_prefix_suffix else getattr(user, "suffix", None),
    ]

    # Filter out None/empty values and strip whitespace
    name = " ".join(part.strip() for part in name_parts if part and part.strip())

    if name:
        return name

    # Fall back to username
    username = getattr(user, "username", None)
    return username if username else "-"


def format_datetime_to_local_date(dt: datetime, fmt: str = "%Y-%m-%d") -> str:
    """
    Convert a datetime to local timezone and format as a date/datetime string.

    Django stores datetimes in UTC. This function converts the datetime
    to the local timezone (as configured in Django settings) before
    formatting, ensuring the correct date (and time) is used.

    Args:
        dt: A datetime object (typically stored in UTC)
        fmt: strftime format string (defaults to ``%Y-%m-%d``)

    Returns:
        Formatted string in the local timezone
    """
    local_dt = timezone.localtime(dt)
    return local_dt.strftime(fmt)


def format_date(d: date, fmt: str = "%Y-%m-%d") -> str:
    """
    Format a date object as a string.

    Use this for plain ``date`` fields (e.g. date of birth) which carry no
    timezone information and therefore must not be passed through
    ``timezone.localtime``.

    Args:
        d: A date object
        fmt: strftime format string (defaults to ``%Y-%m-%d``)

    Returns:
        Formatted date string
    """
    return d.strftime(fmt)
