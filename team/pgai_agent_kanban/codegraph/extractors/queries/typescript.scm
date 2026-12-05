; TypeScript tag query for the generic tree-sitter extractor (generic_treesitter.py).
;
; Each pattern captures one definition or reference node, named by its
; @definition.* or @reference.* capture, and the identifier it names as @name.
; Every method sits inside its class's span, so `class Tally { record() {} }`
; qualifies as Tally.record. A function or arrow function bound to a name
; (`const scale = (v: number) => ...`) is a function of that name. Signatures
; with no body (overloads, abstract and interface methods) are not definitions.
; The query compiles against both grammars the extractor reads TypeScript
; with: typescript for .ts, tsx for .tsx.

; Functions, generators, and function values bound to a name.
(function_declaration name: (identifier) @name) @definition.function

(generator_function_declaration name: (identifier) @name) @definition.function

(variable_declarator
  name: (identifier) @name
  value: [(arrow_function) (function_expression) (generator_function)]) @definition.function

; Classes, abstract or not, and their methods with a body, including private (#name) ones.
(class_declaration name: (type_identifier) @name) @definition.class

(abstract_class_declaration name: (type_identifier) @name) @definition.class

(method_definition name: [(property_identifier) (private_property_identifier)] @name) @definition.method

; Interfaces, enums and type aliases.
(interface_declaration name: (type_identifier) @name) @definition.class

(enum_declaration name: (identifier) @name) @definition.class

(type_alias_declaration name: (type_identifier) @name) @definition.class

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
