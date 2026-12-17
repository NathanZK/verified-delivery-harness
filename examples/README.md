# Demonstration products

Two small, unrelated products that satisfy the harness's product contract (`harness/product.py`). They are fixtures: the harness never imports
them and has no default product. Select one with `HARNESS_PRODUCT=examples.temperature.product:TemperatureProduct` (or `examples.slugify.product:SlugProduct`).

Each owns its rules, its acceptance criteria, its planted bugs and its build instructions. None of this is the factory's definition of what
software looks like; copy one as a starting point for a real product, which belongs in its own repository.
