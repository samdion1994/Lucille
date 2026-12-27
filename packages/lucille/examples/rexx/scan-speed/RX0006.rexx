/* REXX: scale fixture 06 */
parse arg dataset
if dataset = '' then dataset = 'SCAN.PROD.INPUT'
call 'SP00001'
say 'Processing' dataset
exit 0
