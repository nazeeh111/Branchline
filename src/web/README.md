# Report assets

The viewer embeds the report, CSS, JavaScript, a DM Sans font subset and its license in a single offline HTML file. It does not fetch remote assets. The configuration map evaluates the same decision table as the CLI, showing up to eight varying flags and fixing the rest to the selected assignment.

The query viewer uses the same typeface, base styles and offline template encoding. Its matrix columns correspond to successful compiler batches. Every displayed group is computed by the Rust reader before export. The page only changes the selected batch, node and its neighbors. It uses a bounded navigation history and paginates large matrices. [Try it on the public trace](../../evaluation/results/dependencies/README.md).

The [original variable font](https://github.com/google/fonts/tree/main/ofl/dmsans) is copyright 2014 The DM Sans Project Authors. See [OFL.txt](OFL.txt). The Latin subset is distributed under that license. Its source TTF SHA-256 is `8cd08d97e89c24d0aa92edd2f0f4c8ee6195eee9b7c9f154865a58b02f0c1c0d`. It was produced using FontTools with Unicode ranges U+0000–00FF, U+2000–206F, U+2190–2199, U+2212 and U+2260, all layout features and WOFF compression. The WOFF SHA-256 is `2709d25233d0d5a0d342bd5f608e8e51fdcae50a929e91c2cb418542fd23a40f`.
