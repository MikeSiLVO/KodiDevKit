# Skin Shortcuts integration

## What is Skin Shortcuts?

[script.skinshortcuts](https://github.com/MikeSiLVO/script.skinshortcuts) is a Kodi addon that generates menu XML at runtime. Skins define a template file in `shortcuts/`, and the addon fills it with user-configured menu entries at startup, producing files like `script-skinshortcuts-includes.xml`.

This means some includes and variables exist only once the skin has run in Kodi. KodiDevKit takes their names from the skin's Skin Shortcuts files.

## What KodiDevKit reads

1. **The `shortcuts/` folder**: Every XML file in it is read for references to the skin's variables and maps. The files themselves are not validated (see the end of this page).

2. **The template**: `shortcuts/template.xml` (v2) or `shortcuts/templates.xml` (v3), whichever the checked Kodi version's Skin Shortcuts reads. Its include references count as used, and the variables it declares count as defined.

3. **addon.xml**: Whether the skin imports `script.skinshortcuts` or `script.skinvariables`, see [Files the add-ons write](#files-the-add-ons-write).

## v2 vs v3

| | v2 | v3 |
|---|---|---|
| Template file | `shortcuts/template.xml` | `shortcuts/templates.xml` |
| Override files | `shortcuts/overrides.xml` | Split across multiple files |
| Include syntax | `<include>Name</include>` | `<include content="Name">` and `<skinshortcuts include="Name">` |

Kodi 22 (Piers) and newer get v3, older releases get v2. A skin can ship the files of both; include references and variable declarations in the template of the version not in use do not count.

A skin that imports `script.skinshortcuts` gets one error when the checked release's version cannot serve it:

- Kodi 21 (Omega): the skin imports 3.0.0 or newer, or every Skin Shortcuts file it ships is for v3.
- Kodi 22 (Piers) and newer: `shortcuts/` has neither `menus.xml` nor `views.xml`.

With that error, includes named in either template count as used, and variables declared in either count as defined.

## What KodiDevKit marks as used

These references count as "used" (preventing false unused reports):

- **`$VAR[Name]` / `$ESCVAR[Name]`** in text and attribute values of any file in `shortcuts/` marks the variable as used.
- **`$MAP[...]`** in any file in `shortcuts/` marks the map as used.
- An include name written as a whole word in the template, in text or in any attribute other than `condition` and `name`, marks the include as used. That covers `<include>Name</include>`, `content="Name"`, preset values, `<property value="Name">`, `$INCLUDE[Name]` and `$IF` branches. A name inside `$PROPERTY[...]`, `$VAR[...]` or another lookup does not count.

## What KodiDevKit skips

These are runtime placeholders that cannot be resolved statically:

- **`$SKINSHORTCUTS[...]`**: Skin Shortcuts runtime values (menu labels, paths, etc.).
- **`$PROPERTY[...]`**: Dynamic property values set at runtime.

A variable or include reference whose name holds one of these placeholders is not checked.

## Files the add-ons write

Skin Shortcuts and script.skinvariables write include files into the skin when Kodi runs. A copy of the skin that never ran in Kodi, such as a fresh git clone, does not have them. The names those files will define count as defined either way, as long as `addon.xml` imports the add-on:

| Written by | Names that count as defined |
|---------|---------|
| Skin Shortcuts v3 | The `skinshortcuts-*` includes of the menus in `menus.xml` and the templates in `templates.xml`, the variables in `templates.xml` and the view expressions of `views.xml` |
| Skin Shortcuts v2 | Any `skinshortcuts-*` include, and the variables in `template.xml` |
| script.skinvariables | The variables and expressions in `skinvariables*.xml` and `skinvariables*.json`, the view expressions of `skinviewtypes.json`, the names in the templates of a `skinvariables-generator*.json`, and any `skinvariables-*` include |

Any other include, variable, `$EXP` or constant name without a definition is an error. For a name starting with `skinshortcuts-` or `skinvariables-` in a skin that does not import the add-on, the message says so.

- **A file that is not there yet**: The `<include file="...">` naming it gets a notice that its contents were not checked.
- **`script-skinshortcuts-includes.xml`**: Left out of the label, ID, font and image checks. Nothing it defines is reported as unused.
- **Files script.skinvariables writes**: Issues inside them are not reported.
- **Jump and hover**: `Shift+Enter` on one of these names goes to the line in `shortcuts/` it comes from. Hovering it shows what the add-on wrote, or the element in `shortcuts/` when the file is not there yet. Until then, names from a JSON file or v2 menus have neither, and names from a generator template only jump.

## Excluded from validation

The `shortcuts/` folder is in the default [`validation_exclude`](settings.md#validation) list, so template files themselves are not validated for XML structure issues.
