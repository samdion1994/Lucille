/* REXX: scale fixture 07 */
parse arg dataset
if dataset = '' then dataset = 'SCAN.PROD.INPUT'
call 'SP00001'
say 'Processing' dataset
exit 0
