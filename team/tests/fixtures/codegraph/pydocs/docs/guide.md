# Guide

Each name below is written as code, once.

Discounts come from `inventory.pricing.discount`.

To ship a build, run `tools/deploy.sh`.

Old logs go with `bin/rotate_logs.sh`.

The nightly snapshot is `backup.sh`.

To add stock:

```python
restock(levels, "bolt", 12)
```
