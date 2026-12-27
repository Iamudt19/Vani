/** Keep failed reply requests visible without retrying patient actions. */
export function requireAssistantReply(result:unknown):string {
  if(!result||typeof result!=='object'||!('reply' in result)||typeof result.reply!=='string'||!result.reply.trim()){
    throw Error('The assistant returned an empty response.');
  }
  return result.reply;
}

export function failedReplyMessage(lang:string,outcomeUnknown:boolean):string {
  if(lang==='kn')return outcomeUnknown
    ? 'ನಿಮ್ಮ ವಿನಂತಿಯ ಸ್ಥಿತಿಯನ್ನು ಖಚಿತಪಡಿಸಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ. ಮತ್ತೆ ಪ್ರಯತ್ನಿಸುವ ಮೊದಲು ಬುಕಿಂಗ್ ಅಥವಾ ಪಾವತಿಯ ಸ್ಥಿತಿ ಪರಿಶೀಲಿಸಿ.'
    : 'ಕ್ಷಮಿಸಿ, ಈ ಬಾರಿ ಉತ್ತರವನ್ನು ಪಡೆಯಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಹೇಳಿ ಅಥವಾ ನಿಮ್ಮ ಪ್ರಶ್ನೆಯನ್ನು ಟೈಪ್ ಮಾಡಿ.';
  if(lang==='hi'||lang==='hinglish')return outcomeUnknown
    ? 'आपके अनुरोध की स्थिति की पुष्टि नहीं हो सकी। दोबारा कोशिश करने से पहले बुकिंग या भुगतान की स्थिति जाँचें।'
    : 'माफ़ कीजिए, इस बार जवाब नहीं मिल पाया। कृपया दोबारा बोलें या अपना सवाल टाइप करें।';
  return outcomeUnknown
    ? 'I could not confirm the request outcome. Check booking or payment status before trying again.'
    : 'Sorry, I could not get a reply this time. Please say that again or type your question.';
}
