nextflow.enable.dsl=2

process DEG {
    publishDir "results_nf", mode: 'copy'
    input:
        path counts
        path coldata
    output:
        path 'deg_out.csv'
    script:
        """
        python3 ${projectDir}/compute_deg.py ${counts} ${coldata} deg_out.csv
        """
}

workflow {
    DEG(file(params.counts), file(params.coldata))
}
