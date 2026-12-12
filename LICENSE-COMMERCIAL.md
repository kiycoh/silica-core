# Commercial licensing

silica-core is released under the
[GNU Affero General Public License, version 3 only](LICENSE) (the AGPL). Its
copyright holder, Alessandro Carosia, also licenses it under commercial terms,
for uses the AGPL does not permit and for terms the AGPL does not give.

This page helps you tell which of the two you need. It is a guide, not a
license: it grants nothing beyond the AGPL and restricts nothing the AGPL
allows. Where this page and the AGPL disagree, the AGPL governs. A commercial
license exists only as a written agreement signed by the copyright holder.

Versions up to and including 0.14.1 were released under the MIT license and
remain under it. Later code is under the AGPL wherever it is copied, a fork of
an MIT version included.

## Where the line runs

The AGPL covers silica-core and every work based on it (section 0). It does not
cover separate programs that run beside it (section 5). silica-core offers a
Python interface, a command line and an MCP server
([TOOLS.md](TOOLS.md#surfaces)): the first loads it into your program, the
other two run it beside your program. The copyright holder reads the boundary
accordingly.

A program is **built on silica-core**, and the AGPL covers it as a whole, in
either of two cases:

- it imports `silica_core`, or loads it into its own process in any other way,
  even if it changes no line of silica-core;
- it contains code copied, adapted or translated from silica-core. Code taken
  from an MIT version stays under MIT.

A program is **separate**, and the AGPL does not cover it, when it runs
silica-core as a process of its own and reaches it only through the command
line or the MCP server.

The two lists below follow from that line. Section numbers refer to the
[license text](LICENSE).

## What the AGPL allows at no cost

- **Run it.** Use silica-core unmodified for any purpose, paid work included:
  from the command line, as an MCP server, behind Claude Code, Codex or any
  other agent harness (section 2).
- **Build on it inside your organization.** Modify it, or build your own tools
  on it, with nothing to publish outside your organization, as long as no
  copy leaves it and only people who work for it use those tools (sections 2
  and 13). A contractor who works on them for you alone, or a provider that
  only hosts them for you, counts as part of your organization.
- **Ship it beside other software.** Put silica-core in the same installer or
  container image as programs under any license, closed ones included, as long
  as they remain separate programs (section 5). silica-core keeps its license
  there and comes with its source (sections 4 and 6).
- **Share it on the same terms.** Give silica-core to anyone, modified or built
  into a program of yours, when the whole work goes out under the AGPL with its
  complete corresponding source (sections 5 and 6).
- **Keep what it produces.** Your indexes, notes and search results are yours.
  The AGPL covers the program, not its output (section 2).

## When you need a commercial license

1. **A closed product.** You give or sell to others a program built on
   silica-core, or a version of silica-core you modified (an on-premises
   install, a desktop or mobile app, an appliance), and you will not release
   it under the AGPL.
2. **A closed service.** People outside your organization use, over a network,
   a program built on silica-core, or a version of silica-core you modified,
   and you will not offer them its source (section 13).
3. **A policy against the AGPL.** Your organization does not accept software
   under the AGPL, whatever the use.
4. **Terms the AGPL does not give.** You need a warranty, indemnification,
   service levels or dedicated support. The AGPL provides the software as it is
   (sections 15 and 16).

## What a commercial license is

A commercial license is a separate agreement that takes the place of the AGPL
for the use it names. It is granted to one legal entity, covers the
`silica-core` package and the contents of this repository, and is priced on the
scope of use: seats, running instances or copies distributed. Third-party
dependencies keep their own licenses. It takes away none of the rights the AGPL
gives you.

## How to ask for one

Write to **alessandrocarosia@proton.me** and say what you are building, how
silica-core fits into it and at what scale. You will receive a quote and an
agreement written for your case.

## Why two licenses

The AGPL keeps silica-core free to run and free to build on in the open.
Commercial licenses pay for its upkeep. Both are possible because every line
of silica-core is either the copyright holder's own or comes with a signed
[license grant](CLA.md).
