; C tag query for the generic tree-sitter extractor (generic_treesitter.py).
;
; Each pattern captures one definition or reference node, named by its
; @definition.* or @reference.* capture, and the identifier it names as @name.
; Prototypes (declarations with no body) are not definitions.

; Functions, including those returning a pointer.
(function_definition
  declarator: (function_declarator declarator: (identifier) @name)) @definition.function

(function_definition
  declarator: (pointer_declarator
    declarator: (function_declarator declarator: (identifier) @name))) @definition.function

(function_definition
  declarator: (pointer_declarator
    declarator: (pointer_declarator
      declarator: (function_declarator declarator: (identifier) @name)))) @definition.function

; Structs and unions with a body.
(struct_specifier name: (type_identifier) @name body: (field_declaration_list)) @definition.class

(union_specifier name: (type_identifier) @name body: (field_declaration_list)) @definition.class

; Calls by name, and through a struct member (ops->run(), ops.run()).
(call_expression function: (identifier) @name) @reference.call

(call_expression function: (field_expression field: (field_identifier) @name)) @reference.call

; #include "file.h" and #include <file.h>.
(preproc_include path: (_) @name) @reference.import
