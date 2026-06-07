from icer_agent.pdf_reader import filter_allowed_pages


def test_filter_allowed_pages_excludes_blocked_code_pages():
    pages = {
        22: "CIC principle text",
        23: "sigma delta principle",
        24: "integrator comb decimator",
        25: "frequency response",
        27: "module cic_filter(input clk); endmodule",
    }

    extraction = filter_allowed_pages(
        pages,
        allowed_pages=[22, 23, 24, 25],
        blocked_pages=[27, 28, 29, 30, 31, 32, 33],
        source_path="guide.pdf",
    )

    assert "CIC principle text" in extraction.text
    assert "module cic_filter" not in extraction.text
    assert extraction.manifest["allowed_pages"] == [22, 23, 24, 25]
    assert extraction.manifest["blocked_pages"] == [27, 28, 29, 30, 31, 32, 33]


def test_filter_allowed_pages_refuses_allowed_block_overlap():
    pages = {22: "ok"}

    try:
        filter_allowed_pages(pages, allowed_pages=[22], blocked_pages=[22], source_path="guide.pdf")
    except ValueError as exc:
        assert "overlap" in str(exc)
    else:
        raise AssertionError("Expected overlapping allowed/blocked pages to fail")

