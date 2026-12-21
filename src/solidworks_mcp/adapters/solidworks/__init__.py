"""Grouped SolidWorks mixins for the PyWin32 adapter."""

from .appearance import SolidWorksAppearanceMixin
from .assembly import SolidWorksAssemblyMixin
from .bodies import SolidWorksBodiesMixin
from .configurations import SolidWorksConfigurationsMixin
from .design_measure import SolidWorksDesignMeasureMixin
from .documentation import SolidWorksDocumentationMixin
from .drawing_pack import SolidWorksDrawingPackMixin
from .drawing_review import SolidWorksDrawingReviewMixin
from .drawing_sheets import SolidWorksDrawingSheetsMixin
from .drawing_standard import SolidWorksDrawingStandardMixin
from .entity_refs import SolidWorksEntityIdsMixin
from .equations import SolidWorksEquationsMixin
from .feature_tree import SolidWorksFeatureTreeMixin
from .features import SolidWorksFeaturesMixin
from .flat_pattern import SolidWorksFlatPatternMixin
from .io import SolidWorksIOMixin
from .model_views import SolidWorksModelViewsMixin
from .part_features import SolidWorksPartFeaturesMixin
from .plate_dxfs import SolidWorksPlateDxfsMixin
from .point_marks import SolidWorksPointMarksMixin
from .reference_extras import SolidWorksReferenceExtrasMixin
from .selection import SolidWorksSelectionMixin
from .sheet_metal import SolidWorksSheetMetalMixin
from .sketch import SolidWorksSketchMixin
from .sketch_curves import SolidWorksSketchCurvesMixin
from .sketch_inspection import SolidWorksSketchInspectionMixin
from .solid_edits import SolidWorksSolidEditsMixin
from .swept import SolidWorksSweptMixin
from .templates import SolidWorksTemplatesMixin
from .threads import SolidWorksThreadsMixin
from .topology import SolidWorksTopologyMixin
from .tree_edits import SolidWorksTreeEditsMixin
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
    "SolidWorksEntityIdsMixin",
    "SolidWorksTopologyMixin",
    "SolidWorksDesignMeasureMixin",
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
    "SolidWorksFlatPatternMixin",
    "SolidWorksIOMixin",
    "SolidWorksPartFeaturesMixin",
    "SolidWorksPlateDxfsMixin",
    "SolidWorksPointMarksMixin",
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
    "SolidWorksSketchCurvesMixin",
    "SolidWorksSketchInspectionMixin",
    "SolidWorksSketchMixin",
    "SolidWorksSolidEditsMixin",
    "SolidWorksTreeEditsMixin",
    "SolidWorksDrawingReviewMixin",
    "SolidWorksModelViewsMixin",
    "SolidWorksSweptMixin",
    "SolidWorksTemplatesMixin",
    "SolidWorksThreadsMixin",
]
