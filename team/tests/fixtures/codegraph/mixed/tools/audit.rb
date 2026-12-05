# Audit stock levels against the restock report.

def audit_levels(items)
  items.select { |_name, level| level < 10 }.keys
end

def run_restock
  system("bash", "bin/restock.sh")
end

puts audit_levels({ "bolts" => 4, "nuts" => 12 })
run_restock
