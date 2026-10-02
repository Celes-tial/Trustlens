# Document fixtures (offline, synthetic)

All content is invented for parser tests. Nothing is copied from a real publication.

| File | Type | Purpose |
|---|---|---|
| `academic_paper.pdf` | PDF, 1 page | ordinary paper prose: title, abstract, numbered sections, `14.5%` in prose |
| `report_with_tables.pdf` | PDF, 2 pages | report whose headline `14.5%` appears **only** in a ruled table; second table on page 2 |
| `multipage_stats.pdf` | PDF, 3 pages | statistics spread across pages (`14.5%` on page 2), bare page-number footers |
| `corrupt_truncated.pdf` | corrupt | first 900 bytes of `academic_paper.pdf` |
| `article_clean.html` | HTML | ordinary article page: title, headings, paragraphs, list, one script |
| `article_noisy.html` | HTML | nav, cookie banner, sidebar, ads, footer, forms, share tools + meaningful main content with a table |

Regenerate the PDFs (deterministic metadata) with `py -m tests.fixtures.documents.make_fixtures` from `backend/`.
