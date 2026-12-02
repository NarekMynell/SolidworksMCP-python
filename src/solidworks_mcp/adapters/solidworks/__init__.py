"""Grouped SolidWorks mixins for the PyWin32 adapter."""

from .appearance import SolidWorksAppearanceMixin
from .assembly import SolidWorksAssemblyMixin
from .bodies import SolidWorksBodiesMixin
from .configurations import SolidWorksConfigurationsMixin
from .documentation import SolidWorksDocumentationMixin
from .drawing_pack import SolidWorksDrawingPackMixin
from .drawing_sheets import SolidWorksDrawingSheetsMixin
from .drawing_standard import SolidWorksDrawingStandardMixin
from .equations import SolidWorksEquationsMixin
from .feature_tree import SolidWorksFeatureTreeMixin
from .features import SolidWorksFeaturesMixin
from .io import SolidWorksIOMixin
from .part_features import SolidWorksPartFeaturesMixin
from .reference_extras import SolidWorksReferenceExtrasMixin
from .selection import SolidWorksSelectionMixin
from .sheet_metal import SolidWorksSheetMetalMixin
from .sketch import SolidWorksSketchMixin
from .swept import SolidWorksSweptMixin
from .templates import SolidWorksTemplatesMixin
from .threads import SolidWorksThreadsMixin
from .web_model import SolidWorksWebModelMixin
from .weldment_cuts import SolidWorksWeldmentCutsMixin
from .weldment_patterns import SolidWorksWeldmentPatternsMixin
from .weldment_plates import SolidWorksWeldmentPlatesMixin
from .weldment_profiles import SolidWorksWeldmentProfilesMixin
from .weldment_vents import SolidWorksWeldmentVentsMixin
from .weldment_welds import SolidWorksWeldmentWeldsMixin
from .weldments import SolidWorksWeldmentsMixin

__all__ = [
    "SolidWorksAppearanceMixin",
    "SolidWorksAssemblyMixin",
    "SolidWorksBodiesMixin",
    "SolidWorksConfigurationsMixin",
    "SolidWorksDocumentationMixin",
    "SolidWorksDrawingPackMixin",
    "SolidWorksDrawingSheetsMixin",
    "SolidWorksDrawingStandardMixin",
    "SolidWorksEquationsMixin",
    "SolidWorksFeatureTreeMixin",
    "SolidWorksFeaturesMixin",
    "SolidWorksIOMixin",
    "SolidWorksPartFeaturesMixin",
    "SolidWorksReferenceExtrasMixin",
    "SolidWorksSelectionMixin",
    "SolidWorksSheetMetalMixin",
    "SolidWorksWeldmentCutsMixin",
    "SolidWorksWeldmentPatternsMixin",
    "SolidWorksWeldmentPlatesMixin",
    "SolidWorksWebModelMixin",
    "SolidWorksWeldmentProfilesMixin",
    "SolidWorksWeldmentVentsMixin",
    "SolidWorksWeldmentWeldsMixin",
    "SolidWorksWeldmentsMixin",
    "SolidWorksSketchMixin",
    "SolidWorksSweptMixin",
    "SolidWorksTemplatesMixin",
    "SolidWorksThreadsMixin",
]
