# Prints the result of the chain; no extractor reads Ruby.
def chain_report
  puts `python3 -c "from chain.a import step_a; print(step_a())"`
end

chain_report
