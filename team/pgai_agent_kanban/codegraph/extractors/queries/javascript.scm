; JavaScript tag query for the generic tree-sitter extractor (generic_treesitter.py).
;
; Each pattern captures one definition or reference node, named by its
; @definition.* or @reference.* capture, and the identifier it names as @name.
; Every method sits inside its class's span, so `class Tally { record() {} }`
; qualifies as Tally.record. A function or arrow function bound to a name
; (`const scale = (v, f) => ...`) is a function of that name; an anonymous one
; passed as an argument is not a definition, so what it calls is owned by the
; definition or file around it. The grammar reads JSX, so .jsx needs no other.

; Functions, generators, and function values bound to a name.
(function_declaration name: (identifier) @name) @definition.function

(generator_function_declaration name: (identifier) @name) @definition.function

(variable_declarator
  name: (identifier) @name
  value: [(arrow_function) (function_expression) (generator_function)]) @definition.function

; Classes and their methods, including private (#name) ones.
(class_declaration name: (identifier) @name) @definition.class

(method_definition name: [(property_identifier) (private_property_identifier)] @name) @definition.method

; Calls by name, as a method (tally.record(), this.#step()), and constructor calls (new Tally()).
(call_expression function: (identifier) @name) @reference.call

(call_expression
  function: (member_expression property: [(property_identifier) (private_property_identifier)] @name)) @reference.call

(new_expression constructor: (identifier) @name) @reference.call

; ES module imports and re-exports, and CommonJS require("..."), quotes stripped.
(import_statement source: (string) @name) @reference.import

(export_statement source: (string) @name) @reference.import

(call_expression
  function: (identifier) @_require
  arguments: (arguments . (string) @name)
  (#eq? @_require "require")) @reference.import
