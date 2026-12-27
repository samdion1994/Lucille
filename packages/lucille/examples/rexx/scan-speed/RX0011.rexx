/* REXX: scale fixture 11 */
parse arg dataset
if dataset = '' then dataset = 'SCAN.PROD.INPUT'
call 'SP00001'
say 'Processing' dataset
exit 0
