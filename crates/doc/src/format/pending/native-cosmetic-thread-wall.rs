//! Native cosmetic thread records can save the selected wall as `wall { origin_feature, name }`,
//! beside their existing maker and body. Older records have no wall provenance; do not infer it
//! from a diameter, position or face order. Imports and copies without exact history have none.
//! The last release opens newer designs with a warning and keeps fields it cannot read on save.
