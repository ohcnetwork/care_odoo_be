from types import SimpleNamespace

from django.test import SimpleTestCase

from care_odoo.resources.utils import get_all_discounts


class DiscountTests(SimpleTestCase):
    def discounts(self, *components):
        item = SimpleNamespace(unit_price_components=list(components), total_price_components=list(components))
        return get_all_discounts(item)

    def test_a_discount_without_a_code_gets_its_own_group(self):
        coded = {"monetary_component_type": "discount", "factor": 10, "amount": 5, "code": {"code": "staff"}}
        plain = {"monetary_component_type": "discount", "amount": 15.55}
        first, second = self.discounts(coded, plain)
        self.assertEqual((first.discount_group.x_care_id, first.discount_group.name), ("staff", "staff"))
        self.assertEqual((second.discount_group.x_care_id, second.name), ("other", "Other discount"))
        self.assertEqual(float(second.rate), 15.55)
