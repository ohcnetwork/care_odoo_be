from care.emr.models.resource_category import ResourceCategory
from pydantic import BaseModel


class CategoryData(BaseModel):
    category_name: str
    parent_x_care_id: str
    x_care_id: str

    @classmethod
    def of(cls, category: ResourceCategory | None) -> "CategoryData":
        """Care allows charge items without a category, and Odoo doesn't: those share one."""
        if not category:
            return cls(category_name="Uncategorized", parent_x_care_id="", x_care_id="uncategorized")
        return cls(
            category_name=category.title,
            parent_x_care_id=str(category.parent.external_id) if category.parent else "",
            x_care_id=str(category.external_id),
        )
