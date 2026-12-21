# HuskarUI shader attribution

The existing `frontend_cpp/qml/shaders/liquid_glass.frag` identifies its bevel/refraction approach as adapted from HuskarUI's HusLiquidGlass. Upstream: <https://github.com/mengps/HuskarUI>. The MIT notice is retained in [LICENSE](LICENSE), fetched from upstream's `master/LICENSE` (Git blob `eaad237594411bf635ead338847a0d6d6cab0839`). This adds the missing notice; it does not add the HuskarUI library as a dependency.

The QSB resources are the existing assets inherited through PR #6. `husliquidglass.vert.qsb` has no corresponding editable vertex source in that PR or the accepted local tree; it is retained unchanged as an embedded static shader resource. Application source compilation uses that resource directly. Regenerating that particular shader from its original source remains outside the verified build scope. The other checked-in shader source files remain alongside their existing QSB assets.
