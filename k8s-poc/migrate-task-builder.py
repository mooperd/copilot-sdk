#!/usr/bin/env python3
"""
Reads action class names from Actions_list.txt and generates a templated
instruction document for an AI agent to produce migration master plans.
"""

import sys
from pathlib import Path

TEMPLATE = """
================================================================================
TASK: Migration Master Plan for `{action_name}`
================================================================================

Investigate the legacy Struts Action class `{action_name}` in this codebase and
produce a detailed migration master plan to migrate it from `BaseAction`/
`ActionSupport` to the `UIServiceAwareActionBase` framework.

Read `.ai/uiframework.md` for the full framework standards before starting.

## Investigation Steps

1. **Locate the source**: Find `{action_name}.java` in the codebase. Read the
   full file. Identify:
   - The package it belongs to
   - All interfaces it implements (especially domain marker interfaces like
     `MedicationAction`, `DiaryAction`, `LibraryAction` — these control security
     interceptor stacks and MUST be preserved)
   - All action methods (execute, display, submit, or DMI methods)
   - Any form beans or DTOs it currently uses
   - All injected dependencies (Spring beans, managers, services)
   - Whether it accesses `LoggedInEHRRequestContext`

2. **Find the Struts XML mapping**: Search `struts-*.xml` files for the action
   name. Record:
   - The action mapping name and namespace
   - The result definitions (JSP paths, redirects)
   - The interceptor stack applied (from the package or action level)
   - Any DMI method restrictions

3. **Find the JSP(s)**: Read every JSP referenced in the Struts results. Record:
   - All EL expressions used (e.g. `${{fieldName}}`, `${{dto.property}}`)
   - Any conditional logic that must become `@Value.Derived` booleans
   - Form fields and their names (these become Request DTO fields)
   - Any scriptlets or tag libraries in use

4. **Find existing tests**: Search for tests that reference `{action_name}`:
   - Unit tests in `*Test.java` or `*Spec.java`
   - E2E Selenium tests that navigate to this action's URL
   - Count of `-approved.json` expectation files that reference the action URL

5. **Determine the target base class**: Based on the action's behaviour, select:
   - `UIServiceAwareDisplayActionBase` — GET/display only, no form
   - `UIServiceAwareFormActionBase` — form display + POST submission
   - `LoggedInUIServiceAwareFormAction` — form with `LoggedInEHRRequestContext`
   - `LoggedInUIServiceAwareStreamingFormAction` — streaming/download response

6. **Check for fat action decomposition**: If the action has multiple DMI
   methods, plan the split:
   - One new Action per operation/JSP
   - Each sub-action gets its own UIService (or shares one if strongly related)
   - Redirect results between sub-actions in `struts-*.xml`
   - The original fat action is deleted after all sub-actions are complete

## Report Format

Write the report to `ui-refactor/plans/{action_name}.md` using EXACTLY this
structure:

```markdown
# Migration Plan: {action_name}

## Summary

One paragraph describing what this action does, who uses it, and the
complexity of the migration.

## Current State

### Source Location
- **File**: `<full path to {action_name}.java>`
- **Package**: `<package name>`
- **Current base class**: `<what it extends>`
- **Marker interfaces**: `<list all interfaces, or "None">`

### Struts Mapping
- **XML file**: `<which struts-*.xml>`
- **Action name**: `<the mapped name>`
- **Namespace**: `<namespace>`
- **Interceptor stack**: `<stack name>`
- **Results**: list each result name → JSP path or redirect

### Action Methods
For each method in the action:
- **Method name**: what it does, whether it is GET or POST behaviour

### Dependencies
List every injected dependency (Spring bean / manager / service).

### JSP(s)
For each JSP:
- **File**: `<path>`
- **EL expressions used**: list key expressions
- **Form fields**: list field names and types
- **Conditional logic**: list any conditionals that need `@Value.Derived`

## Migration Plan

### Target Base Class
State which `UIServiceAwareActionBase` subclass to use and why.

### Fat Action Split
If the action needs splitting, list each sub-action:
| Sub-Action Class | Method(s) | JSP | HTTP Verb |
|---|---|---|---|

If no split needed, state "Single action — no split required."

### New Artifacts

For each new file to create, specify:

#### Request DTO: `<ClassName>`
- Package: `<package>`
- Fields (with types)
- Annotations: `@Value.Immutable`, `@Value.Modifiable`, `@Value.Style(...)`

#### Page DTO: `<ClassName>`
- Package: `<package>`
- Fields (with types)
- `@Value.Derived` booleans needed for JSP

#### UIService: `<ClassName>`
- Package: `<package>`
- Dependencies to inject
- Methods: display / submit / etc.
- Uses `ActionResultBuilder`

#### Action: `<ClassName>`
- Package: `<package>`
- Extends: `<base class>`
- Implements: `<marker interfaces>`

#### Internal Test API Controller: `<ClassName>`
- `@Profile(E2E)` `@RestController`
- Endpoints exposed

### Modified Files
- `struts-*.xml`: describe exact changes
- JSP: describe EL expression changes
- `BaseStrutsSpringTest`: add UIService to `permittedMocks`

### E2E Expectation Impact
- Estimated number of `-approved.json` files affected
- Old action URL → New action URL (for sed/find-replace)

## Known Knowns
Facts established with certainty from reading the source code:
- (list concrete facts: exact file paths, field names, method signatures, etc.)

## Known Unknowns
Questions that need to be answered before or during implementation:
- (list things you could not determine from the source alone)
- (e.g. "Does the interceptor stack X also apply filtering for Y?")
- (e.g. "Is field Z actually used or is it dead code?")

## Ambiguities
Design decisions where multiple valid approaches exist:
- (e.g. "This action could be Display-only or Form-based depending on
   whether the hidden submit is triggered by JS")
- (e.g. "The shared service could be reused from X or a new one created")
- For each ambiguity, state the options and recommend one with reasoning.

## Unknown Unknowns
Potential risks that cannot be fully assessed from static analysis alone:
- Runtime JSP EL failures (expressions fail silently)
- Interceptor ordering effects that only manifest at runtime
- Browser-specific behaviour in the JSP rendering
- Race conditions in concurrent form submissions
- Any other risks that would only surface during E2E testing
```

## Commit

After writing the report, create a single self-contained commit with message:
`ui-refactor: add migration plan for {action_name}`

Do NOT implement the migration. Only produce the plan and commit it.

It is extremely important that each report is committed immediately after writing, to preserve the context for the next action's investigation. DO NOT write multiple reports before committing. Each report must be its own commit with a clear message referencing the action name.

Writing the report and committing it is a singe atomic task. Do not break it up.

"""


def main():
    actions_file = Path(__file__).parent / "Actions_list.txt"
    if not actions_file.exists():
        print(f"Error: {actions_file} not found", file=sys.stderr)
        sys.exit(1)

    actions = [
        line.strip()
        for line in actions_file.read_text().splitlines()
        if line.strip()
    ]

    output = f"# Migration Master Plan Instructions\n"
    output += f"# Generated for {len(actions)} action classes\n"
    output += f"#\n"
    output += f"# Process each task sequentially. After completing one task,\n"
    output += f"# move to the next. Each task is self-contained.\n"

    for i, action in enumerate(actions, 1):
        output += f"\n# --- Task {i} of {len(actions)} ---"
        output += TEMPLATE.format(action_name=action)

    out_path = Path(__file__).parent / "migration-instructions.txt"
    out_path.write_text(output)
    print(f"Written {len(actions)} task instructions to {out_path}")


if __name__ == "__main__":
    main()
