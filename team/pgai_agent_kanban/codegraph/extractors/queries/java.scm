; Java tag query for the generic tree-sitter extractor (generic_treesitter.py).
;
; Each pattern captures one definition or reference node, named by its
; @definition.* or @reference.* capture, and the identifier it names as @name.
; Every method sits inside its type's span, so `class Tally { void record() }`
; qualifies as Tally.record, a nested type as Outer.Inner. A constructor is a
; method named for its class (Tally.Tally). Abstract and interface methods with
; no body are not definitions; an interface's default methods are.

; Classes, interfaces, enums and records.
(class_declaration name: (identifier) @name) @definition.class

(interface_declaration name: (identifier) @name) @definition.class

(enum_declaration name: (identifier) @name) @definition.class

(record_declaration name: (identifier) @name) @definition.class

; Methods with a body, and constructors.
(method_declaration name: (identifier) @name body: (block)) @definition.method

(constructor_declaration name: (identifier) @name) @definition.method

; Calls by name, through a value or a type (add(), tally.record(), Report.printTotal()).
(method_invocation name: (identifier) @name) @reference.call

; Constructor calls, by the type they create (new Tally(), new Box<Integer>()).
(object_creation_expression type: (type_identifier) @name) @reference.call

(object_creation_expression type: (generic_type (type_identifier) @name)) @reference.call

; Imports, as written without the wildcard (ledger.util.MathX.add, java.util).
(import_declaration [(identifier) (scoped_identifier)] @name) @reference.import
