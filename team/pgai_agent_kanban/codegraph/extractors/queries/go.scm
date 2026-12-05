; Go tag query for the generic tree-sitter extractor (generic_treesitter.py).
;
; Each pattern captures one definition or reference node, named by its
; @definition.* or @reference.* capture, and the identifier it names as @name.
; A method captures its receiver's type as @container, so
; `func (t *Tally) Record()` qualifies as Tally.Record. Interface method
; signatures are not definitions.

; Functions.
(function_declaration name: (identifier) @name) @definition.function

; Methods, qualified by the receiver type, by value or pointer, generic or not.
(method_declaration
  receiver: (parameter_list
    (parameter_declaration
      type: [
        (type_identifier) @container
        (pointer_type (type_identifier) @container)
        (generic_type type: (type_identifier) @container)
        (pointer_type (generic_type type: (type_identifier) @container))
      ]))
  name: (field_identifier) @name) @definition.method

; Named types: structs, interfaces and the rest.
(type_spec name: (type_identifier) @name) @definition.class

; Calls by name, and through a package or value (mathx.Add(), t.Record()).
(call_expression function: (identifier) @name) @reference.call

(call_expression function: (selector_expression field: (field_identifier) @name)) @reference.call

; Import paths, quotes stripped ("example.com/ledger/mathx").
(import_spec path: (_) @name) @reference.import
