# Harbor SSH development

- Implement feature and behavior changes for both Linux and Windows. Test both clients and document any platform differences.
- Keep README.md in English. Whenever you add a UI language to i18n.LANGUAGES, write a complete manual/README.<code>.md with screenshots in manual/images/<code>/ in that language as part of the same change. Use the exact language code from i18n.py. Link all available languages at the top of every README.
- Keep the installation, usage, backup, update and build instructions in sync across translations. Run python3 packaging/check_readmes.py before releasing.
