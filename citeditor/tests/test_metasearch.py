"""Key / author / year search (citeditor.metasearch): works from the bib alone (no refengine pool)."""
from __future__ import annotations

from citeditor.bib import Bib
from citeditor.metasearch import MetaSearch, norm

BIB = r"""
@article{Ferrandi1991,
  author = {Ferrandi, Marta and Okonkwo, Samuel},
  title = {Lattice cooling of layered crystals by stimulated {R}aman scattering},
  journal = {Synth. J. Heat}, year = {1991}, doi = {10.0000/synth.1991.1}
}
@article{Ferrandi1992,
  author = {Ferrandi, Marta and Okonkwo, Samuel},
  title = {Measurement of the thermal conductivity of a single flake},
  year = {1992}
}
@article{Lefevre1989,
  author = {Lef{\`e}vre, Claire J.},
  title = {Phonon spectroscopy with internal state labelling},
  year = {1989}
}
@article{Haldor2011,
  author = {Haldor, Nils and Lef{\`e}vre, Claire J. and Stramm, Pia},
  title = {Does a suspended bridge test the phonon lifetime?},
  year = {2011}
}
@article{DeValmont2024,
  author = {d'Aubrac de Valmont, Lena and Des Pr{\'e}s, Odile and Marchetti, Bruno},
  title = {Phonon transport at arbitrary orientations and strain rates},
  journal = {Synth. Commun.}, year = {2024}, doi = {10.0000/synth.2024.1}
}
@article{Grunwald2008,
  author = {Gr{\"u}nwald, Holger and Tavaglio, Remo},
  title = {Heat flow through stacks of up to 24 layers},
  date = {2008-05-06}
}
"""


def ms(tmp_path):
    p = tmp_path / "references.bib"
    p.write_text(BIB)
    return MetaSearch(Bib(p), None)


def keys(res):
    return [r["key"] for r in res]


def test_norm_strips_latex_and_umlauts():
    assert norm(r"Gr{\"u}nwald") == "grunwald" and norm("Grünwald") == "grunwald" and norm(r"Lef{\`e}vre") == "lefevre"


def test_exact_key_and_prefix(tmp_path):
    m = ms(tmp_path)
    assert keys(m.search("Ferrandi1991"))[0] == "Ferrandi1991"
    assert keys(m.search("ferrandi1991"))[0] == "Ferrandi1991"
    assert set(keys(m.search("Ferra"))) == {"Ferrandi1991", "Ferrandi1992"}
    assert m.search("Ferrandi1991")[0]["match"] == "key"


def test_author_year_and_coauthor(tmp_path):
    m = ms(tmp_path)
    assert keys(m.search("Ferrandi Okonkwo 1991")) == ["Ferrandi1991"]
    assert keys(m.search("Okonkwo 1992")) == ["Ferrandi1992"]
    assert keys(m.search("Grünwald 2008")) == ["Grunwald2008"]           # umlaut in query and bib, year from 'date'
    assert keys(m.search("tavaglio")) == ["Grunwald2008"]
    assert m.search("tavaglio")[0]["match"] == "author"


def test_first_author_ranks_before_coauthor(tmp_path):
    assert keys(ms(tmp_path).search("Lefèvre")) == ["Lefevre1989", "Haldor2011"]


def test_no_false_hits(tmp_path):
    m = ms(tmp_path)
    assert m.search("1991") == []                                       # a bare year is not a search
    assert m.search("Raman scattering") == []                          # title words alone: left to text search
    assert m.search("Ferrandi 1995") == []


def test_result_shape(tmp_path):
    r = ms(tmp_path).search("Ferrandi Okonkwo 1991")[0]
    assert r["year"] == 1991 and r["doi"] == "10.0000/synth.1991.1" and r["passages"] == []
    assert "Ferrandi" in r["authors"] and not any(k.startswith("_") for k in r)


def test_particles_glued_years_and_titles(tmp_path):
    m = ms(tmp_path)
    for q in ("Valmont", "Valmont2024", "dAubrac2024", "d'Aubrac de Valmont", "DeValmont2024", "Marchetti 2024",
              "Phonon transport at arbitrary orientations and strain rates", "arbitrary orientations strain"):
        assert keys(m.search(q))[:1] == ["DeValmont2024"], q
    assert m.search("arbitrary orientations strain")[0]["match"] == "title"
    assert m.search("Valmont2024")[0]["match"] == "author"
    assert m.search("phonon transport") == []                       # short topic queries: left to text search
    assert keys(m.search("Ferrandi1991")) == ["Ferrandi1991"]           # glued key still exact
