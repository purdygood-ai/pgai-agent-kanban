; Rust tag query for the generic tree-sitter extractor (generic_treesitter.py).
;
; Each pattern captures one definition or reference node, named by its
; @definition.* or @reference.* capture, and the identifier it names as @name.
; A method in an impl block captures the implemented type as @container, so
; `impl Tally { fn record }` and `impl Describe for Tally { fn describe }` both
; qualify as Tally.record and Tally.describe. A trait is itself a definition, so
; its provided methods qualify by span (Describe.headline). Signatures with no
; body are not definitions. Calls inside a macro's token tree (assert_eq!(f(x)))
; are not parsed by the grammar and so are not recorded.

; Free functions: at the top level, in an inline module, and nested in a block.
(source_file (function_item name: (identifier) @name) @definition.function)

(mod_item body: (declaration_list (function_item name: (identifier) @name) @definition.function))

(block (function_item name: (identifier) @name) @definition.function)

; Methods in an impl block, qualified by the implemented type.
(impl_item
  type: [
    (type_identifier) @container
    (generic_type type: (type_identifier) @container)
    (scoped_type_identifier name: (type_identifier) @container)
  ]
  body: (declaration_list (function_item name: (identifier) @name) @definition.method))

; Provided methods in a trait, qualified by the trait's span.
(trait_item body: (declaration_list (function_item name: (identifier) @name) @definition.method))

; Structs, enums, unions and traits.
(struct_item name: (type_identifier) @name) @definition.class

(enum_item name: (type_identifier) @name) @definition.class

(union_item name: (type_identifier) @name) @definition.class

(trait_item name: (type_identifier) @name) @definition.class

; Calls by name, by path (Tally::new(), util::add()) and as a method (t.record()).
(call_expression function: (identifier) @name) @reference.call

(call_expression function: (scoped_identifier name: (identifier) @name)) @reference.call

(call_expression function: (field_expression field: (field_identifier) @name)) @reference.call

; use paths, recorded as written (crate::util::{add, scale}).
(use_declaration argument: (_) @name) @reference.import
