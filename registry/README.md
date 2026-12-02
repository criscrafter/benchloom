# Sharing plugins

**Plugins → Browse online** in the app (or `benchloom plugins search` and
`benchloom plugins install <id>`) lists plugins others wrote. The list lives in
its own repository,
[Benchloom-Plugin-Registry](https://github.com/criscrafter/Benchloom-Plugin-Registry).

Each listed version was read by a maintainer before it was listed, and Benchloom
installs it only when the download has exactly the listed checksum. Plugins are
still Python code written by their authors: install plugins from people you
trust.

## Give a plugin to someone

In **Plugins**, select the plugin and choose **Share → Save as .zip**. Send the
file however you like; the other person installs it with **Install from .zip**.

On the command line: `benchloom plugins export <plugin-id>`.

## Offer a plugin to everyone

Select the plugin and choose **Share → Submit to the online list**. Benchloom
saves the plugin as a .zip and opens a form in your browser, already filled in.
Drag the .zip into the form, say which instruments you tried it with, and press
**Create**. You need a free GitHub account.

On the command line: `benchloom plugins submit <plugin-id>` saves the .zip and
prints the form's address.

An automatic check answers on the form's page within a minute or two. A
maintainer then reads the code; once it is approved, the plugin is in
**Browse online**. A newer version is submitted the same way, with a higher
version number in `plugin.toml`.

## Your own list

A company can keep its own list in the same format: set `plugin_index` in
`~/.benchloom/config.json` to its https:// address or to a file path. Copy
the registry's `index.json` as a start; `benchloom plugins entry my.zip --url URL`
prints the entry for a .zip that will be downloadable from URL.

*(`index.json` next to this file is the list Benchloom 0.2.2 and older read. It
stays empty; newer versions read the registry repository.)*
