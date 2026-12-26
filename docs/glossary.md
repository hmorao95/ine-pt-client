# Glossary

```{glossary}
indicator
  An INE statistical series, identified by its code (`varcd`), e.g. `0011889`,
  the industrial production index by CAE Rev. 3 division.

varcd
  The indicator code the API takes. It is passed on exactly as typed, so leading
  zeros are kept.

metadata
  What `pindicaMeta.jsp` describes about an indicator: name, frequency, unit,
  dimensions and their categories. Read into {py:class}`~ine.models.Metadados` by
  {py:meth}`~ine.client.INEClient.metadados`.

dimension
  A classification axis of an indicator ({py:class}`~ine.models.Dimensao`), numbered
  from 1. Dimension 1 is always time; the others (geography, CAE division, ...)
  are filtered on the server through `dims`.

category
  One value of a dimension ({py:class}`~ine.models.Categoria`), with a code and a
  label. For dimension 1, a category is a period.

period
  A time category. Its code (`periodo_cod`, e.g. `S3A201501`) and label (e.g.
  `Janeiro de 2015`) are parsed to the period start date (`periodo`, or `date`
  in the tidy shape) by {py:func}`~ine.periods.parse_periodo`, preferring the
  metadata's `categ_ord` (`AAAAMMDD`). A cumulative period (`S18A202503`,
  January to March 2025) gets the first day of its last month.

batch
  A request for several periods at once (comma-separated `Dim1`). When the API
  answers only one period per request, the client falls back to
  period-by-period requests.

convention sign
  INE's flag on a cell (`sinal_conv`), with its meaning in `sinal_conv_desc`,
  e.g. "Dado confidencial". Confidential cells have `valor` = `NaN`.

tidy shape
  The long, English-named layout (`date`, `indicator`, `geo`, `dim_N`, `value`,
  `unit`) shared by the author's API wrappers, returned with `tidy=True`.
```
